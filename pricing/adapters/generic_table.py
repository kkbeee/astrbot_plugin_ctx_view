"""通用 HTML 表格价格解析器。

给「模型列 + 输入 / 输出 / 缓存命中」列齐全的官方定价页兜底。只认表头关键词，
识别不出模型名或价格的表直接跳过；同一个模型出现多行（分档价）时整条跳过。
通用解析同样要过 Schema，不能因为页面上出现数字就生成价格。
"""

from __future__ import annotations

import re

from .base import AdapterError, BaseAdapter, ParsedPrice
from .html_tables import html_tables, number

_SKIP_WORDS = ("live", "transcribe", "tts", "embedding", "image", "audio", "robotics")


def _find(headers: list[str], words: tuple[str, ...], *, exclude: tuple[str, ...] = ()) -> int | None:
    for index, header in enumerate(headers):
        text = header.lower()
        if any(word in text for word in exclude):
            continue
        if any(word in text for word in words):
            return index
    return None


class GenericTableAdapter(BaseAdapter):
    name = "generic_table"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        default_currency = str(source.get("currency") or "USD").upper()
        found: dict[str, dict[str, dict[str, float]]] = {}
        duplicated: set[str] = set()
        display: dict[str, str] = {}
        currencies: dict[str, str] = {}

        for rows in html_tables(text or ""):
            if len(rows) < 2:
                continue
            headers = rows[0]
            col_model = _find(headers, ("model", "模型"), exclude=("version", "版本"))
            col_input = _find(headers, ("input", "输入"), exclude=("cache", "缓存"))
            col_output = _find(headers, ("output", "输出"))
            col_hit = _find(headers, ("cache hit", "cached input", "缓存命中", "cache read"))
            if col_model is None or col_input is None or col_output is None:
                continue
            header_text = " ".join(headers).lower()
            currency = _currency(header_text) or default_currency
            for row in rows[1:]:
                if len(row) <= max(col_model, col_input, col_output):
                    continue
                name = re.sub(r"<[^>]+>", "", row[col_model]).strip()
                name = re.sub(r"\s*[（(]\s*\d+\s*[）)]\s*$", "", name)
                if not name or any(word in name.lower() for word in _SKIP_WORDS):
                    continue
                input_price = number(row[col_input])
                output_price = number(row[col_output])
                if input_price is None or output_price is None:
                    continue
                items: dict[str, dict[str, float]] = {
                    "input_miss": {"standard": input_price},
                    "output": {"standard": output_price},
                }
                if col_hit is not None and col_hit < len(row):
                    hit = number(row[col_hit])
                    if hit is not None:
                        items["input_hit"] = {"standard": hit}
                key = name.lower()
                if key in found:
                    duplicated.add(key)
                found[key] = items
                display[key] = name
                currencies[key] = currency

        result: list[ParsedPrice] = []
        for key, items in found.items():
            if key in duplicated:
                continue
            result.append(
                ParsedPrice(
                    model=key,
                    display_name=display.get(key) or key,
                    prices=items,
                    currency=currencies.get(key, default_currency),
                )
            )
        if not result:
            raise AdapterError("页面里没有识别出按 token 计价的模型表格")
        return result


def _currency(text: str) -> str | None:
    lowered = str(text or "").lower()
    if "$" in lowered or "usd" in lowered or "美元" in lowered:
        return "USD"
    if "¥" in lowered or "元" in lowered or "cny" in lowered or "人民币" in lowered:
        return "CNY"
    return None
