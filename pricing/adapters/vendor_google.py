"""Google Gemini 官方定价页解析器。

``ai.google.dev/gemini-api/docs/pricing`` 的每张价格表都嵌在页面里，但被实体
转义过（``&lt;table&gt;``），并且按模型分节，形如::

    ## Gemini 3.8 Flash {#gemini-3.8-flash}
    *[`gemini-3.8-flash`](/docs/models/gemini-3.8-flash)*
    ...
    Standard <table> ... Input price ... $0.75 through December 31, 2026.
    $1.50 starting January 1, 2027. ... </table>

解析器先取可见文本再反转义，按 ``## <标题> {#...}`` 切节，再从每节第一张
带 ``Input price`` 的表里取输入 / 输出 / 缓存命中价。带「through … starting …」
的促销价会同时记下当前价与生效时间，交给目录的 ``next_prices`` 处理。

只保留按 token 计价的文本模型；TTS / Live / Transcribe / Embedding / 图像等
按次或按音频计价的模型直接跳过。
"""

from __future__ import annotations

import re
from html import unescape

from .base import AdapterError, BaseAdapter, ParsedPrice
from .html_tables import html_tables, visible_text_with_tables

_HEADING = re.compile(r"##\s+([^#]{1,80}?)\s*\{#")
_MODEL_LINK = re.compile(r"\[`([A-Za-z0-9][A-Za-z0-9._-]*)`\]\(/docs/models/")
_MODEL_QUERY = re.compile(r"[?&]model=([A-Za-z0-9][A-Za-z0-9._-]*)")
_SKIP_WORDS = (
    "live",
    "transcribe",
    "tts",
    "embedding",
    "image",
    "audio",
    "robotics",
    "computer-use",
    "native-audio",
)
_SKIP_TITLE_WORDS = ("Live", "Transcribe", "TTS", "Embedding", "Image", "Audio", "Omni")


class GoogleAdapter(BaseAdapter):
    name = "vendor_google"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        visible = unescape(visible_text_with_tables(text))
        headings = list(_HEADING.finditer(visible))
        result: list[ParsedPrice] = []
        for index, heading in enumerate(headings):
            title = heading.group(1).strip()
            if not title.startswith("Gemini"):
                continue
            if any(word in title for word in _SKIP_TITLE_WORDS):
                continue
            end = headings[index + 1].start() if index + 1 < len(headings) else len(visible)
            body = visible[heading.end() : end]
            model = _model_id(body)
            if not model or any(word in model.lower() for word in _SKIP_WORDS):
                continue
            parsed = self._parse_section(body)
            if parsed is None:
                continue
            prices, next_prices, effective_at, note = parsed
            result.append(
                ParsedPrice(
                    model=model,
                    display_name=title,
                    prices=prices,
                    currency="USD",
                    next_prices=next_prices,
                    effective_at=effective_at,
                    notes=note,
                )
            )
        if not result:
            raise AdapterError("Gemini 定价页里没有解析到按 token 计价的模型")
        return result

    @staticmethod
    def _parse_section(body: str):
        for table_html in re.findall(r"<table>.*?</table>", body, re.DOTALL):
            tables = html_tables(table_html)
            if not tables:
                continue
            rows = tables[0]
            table_text = " ".join(" ".join(row) for row in rows)
            if "Input price" not in table_text or "per 1M" not in table_text:
                continue
            cells: dict[str, str] = {}
            for row in rows:
                if not row:
                    continue
                label = row[0].strip().lower()
                if label.startswith("input price"):
                    cells["input"] = row[-1]
                elif label.startswith("output price"):
                    cells["output"] = row[-1]
                elif label.startswith("context caching price"):
                    cells["cache"] = row[-1]
            if "input" not in cells or "output" not in cells:
                return None
            if "image" in cells["output"].lower() or "per image" in cells["output"].lower():
                return None
            input_price = _price_cell(cells["input"])
            output_price = _price_cell(cells["output"])
            if not input_price or not output_price:
                return None
            cache_price = _price_cell(cells.get("cache", ""))
            prices: dict[str, dict[str, float]] = {
                "input_miss": {"standard": input_price["current"]},
                "output": {"standard": output_price["current"]},
            }
            if cache_price:
                prices["input_hit"] = {"standard": cache_price["current"]}
            next_prices = None
            effective_at = None
            scheduled = [
                value
                for value in (input_price, output_price, cache_price)
                if value and value.get("next") is not None
            ]
            if scheduled and all(value.get("effective_at") for value in scheduled):
                dates = {value["effective_at"] for value in scheduled}
                if len(dates) == 1:
                    effective_at = scheduled[0]["effective_at"]
                    next_prices = {
                        "input_miss": {"standard": input_price["next"]},
                        "output": {"standard": output_price["next"]},
                    }
                    if cache_price and cache_price.get("next") is not None:
                        next_prices["input_hit"] = {"standard": cache_price["next"]}
            note = "Google 官方定价页（USD）"
            if next_prices:
                note += f"；{effective_at[:10]} 起有新价"
            return prices, next_prices, effective_at, note
        return None


def _model_id(body: str) -> str | None:
    match = _MODEL_LINK.search(body) or _MODEL_QUERY.search(body)
    return match.group(1) if match else None


def _price_cell(cell: str) -> dict | None:
    """把一格价格文本解析成 ``{current, next?, effective_at?}``；有歧义返回 None。"""
    text = str(cell or "").strip()
    if not text:
        return None
    numbers = re.findall(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text)
    if not numbers:
        return None
    current = float(numbers[0].replace(",", ""))
    if "starting" in text.lower():
        match = re.search(
            r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*starting\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
            text,
            re.IGNORECASE,
        )
        if not match:
            return None
        from datetime import datetime

        try:
            day = datetime.strptime(" ".join(match.group(2).split()), "%B %d, %Y")
        except ValueError:
            return None
        return {
            "current": current,
            "next": float(match.group(1).replace(",", "")),
            "effective_at": day.strftime("%Y-%m-%dT00:00:00+00:00"),
        }
    if len(numbers) != 1:
        # 上下文长度分档或其它多价写法，无法确定统一价
        return None
    return {"current": current}
