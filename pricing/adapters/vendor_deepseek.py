"""DeepSeek 官方「Models & Pricing」页解析器。

页面是一张按模型分列的大表，行里是：

    PRICING(2) | 1M INPUT TOKENS(CACHE HIT) | OFF-PEAK | $0.003 | $0.022
    PEAK | $0.006 | $0.044
    1M INPUT TOKENS(CACHE MISS) | OFF-PEAK | $0.15 | $0.66
    ...
    Concurrency Limit(3) | 2500 | 500

峰谷规则在表格下面的脚注里：峰时 01:00–04:00、06:00–10:00 UTC，周一至周五，
不含中国法定节假日；其余时间半价。旧模型名（别名）也写在脚注里，
模型版本行还会派生聚合渠道常用的 ID（如 DeepSeek-V4.1-Flash-1214 → deepseek-v4.1-flash）。
"""

from __future__ import annotations

import re

from .base import AdapterError, BaseAdapter, ParsedPrice
from .html_tables import html_tables, number, strip_footnote

_LABELS = (
    ("CACHE HIT", "input_hit"),
    ("CACHE MISS", "input_miss"),
    ("OUTPUT", "output"),
)


class DeepSeekAdapter(BaseAdapter):
    name = "vendor_deepseek"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        header = None
        table = None
        for rows in html_tables(text):
            if rows and rows[0] and rows[0][0].strip().upper() == "MODEL" and len(rows[0]) >= 2:
                header, table = rows[0], rows
                break
        if not header or not table:
            raise AdapterError("DeepSeek 定价页里没有找到 MODEL 表头")

        models = [strip_footnote(cell) for cell in header[1:]]
        if not models or not all(models):
            raise AdapterError("DeepSeek 定价页的模型列为空")

        prices: dict[str, dict[str, dict[str, float]]] = {m: {} for m in models}
        currency = "USD"
        current_label: str | None = None
        seen_pricing = False
        for row in table[1:]:
            if not row:
                continue
            band_index = next(
                (
                    index
                    for index, cell in enumerate(row[:3])
                    if cell.strip().upper() in ("PEAK", "OFF-PEAK")
                ),
                None,
            )
            if band_index is None:
                if seen_pricing:
                    # 并发限制等后续行，定价区结束
                    break
                continue
            band = "peak" if row[band_index].strip().upper() == "PEAK" else "offpeak"
            if band_index == 0:
                # 上一行是某个价格项，这一行是同一项的另一个时段
                item = current_label
                values = row[1:]
            else:
                seen_pricing = True
                label = " ".join(row[:band_index]).upper()
                if "PRICING" in label:
                    label = row[band_index - 1].strip().upper()
                item = next((key for marker, key in _LABELS if marker in label), None)
                if item is None:
                    continue
                current_label = item
                values = row[band_index + 1 :]
            if not item:
                continue
            for model, raw in zip(models, values):
                price = number(raw)
                if price is not None:
                    prices[model].setdefault(item, {})[band] = price
                if "$" in raw:
                    currency = "USD"
                elif "¥" in raw or "￥" in raw:
                    currency = "CNY"

        peak_rule = _peak_rule(text)
        aliases = _aliases(text)
        for model, names in _version_aliases(table, models).items():
            bucket = aliases.setdefault(model, [])
            for name in names:
                if name not in bucket:
                    bucket.append(name)
        result: list[ParsedPrice] = []
        for model in models:
            items = prices[model]
            if "input_miss" not in items or "output" not in items:
                continue
            if peak_rule and any(set(tiers) != {"peak", "offpeak"} for tiers in items.values()):
                # 有峰谷规则但某项只解析到一半，整条不要
                continue
            result.append(
                ParsedPrice(
                    model=model,
                    prices=items,
                    currency=currency,
                    aliases=aliases.get(model, []),
                    peak_rule=peak_rule,
                    notes="DeepSeek 官方定价页（USD，峰谷价）",
                )
            )
        if not result:
            raise AdapterError("DeepSeek 页面上没有解析出任何有效模型价格")
        return result


def _peak_rule(text: str) -> dict | None:
    segment = text
    sentence = re.search(r"Peak hours(.{0,240}?UTC)", text, re.IGNORECASE | re.DOTALL)
    if sentence:
        segment = sentence.group(1)
    windows = []
    for match in re.finditer(
        r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})", segment
    ):
        windows.append(
            [
                f"{int(match.group(1)):02d}:{match.group(2)}",
                f"{int(match.group(3)):02d}:{match.group(4)}",
            ]
        )
    if not windows:
        return None
    rule: dict = {"timezone": "UTC", "windows": windows, "weekdays": [1, 2, 3, 4, 5]}
    if re.search(r"excluding\s+Chinese\s+public\s+holidays", text, re.IGNORECASE):
        rule["exclude_cn_public_holidays"] = True
    return rule


def _aliases(text: str) -> dict[str, list[str]]:
    """脚注形如：Use `deepseek-flash` as the model name. ... The legacy names `a` and `b` are still accepted."""
    plain = re.sub(r"<code[^>]*>", "`", text or "")
    plain = re.sub(r"</code>", "`", plain)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = " ".join(plain.split())
    found: dict[str, list[str]] = {}
    for match in re.finditer(
        r"Use `([^`]+)` as the model name\.(.{0,400}?)legacy names (.+?) are still",
        plain,
        re.IGNORECASE,
    ):
        model = match.group(1).strip()
        names = [name.strip() for name in re.findall(r"`([^`]+)`", match.group(3))]
        if model and names:
            found.setdefault(model, []).extend(names)
    if not found:
        for match in re.finditer(r"aliases?\s*[:：]\s*(.+?)(?:\.|$)", plain, re.IGNORECASE):
            names = [name.strip() for name in re.findall(r"`([^`]+)`", match.group(1))]
            if names:
                found.setdefault("deepseek-flash", []).extend(names)
    return found


def _version_aliases(table: list[list[str]], models: list[str]) -> dict[str, list[str]]:
    """从 MODEL VERSION 行派生模型版本别名（DeepSeek-V4.1-Flash-1214 → deepseek-v4.1-flash）。"""
    for row in table[1:]:
        if not row or row[0].strip().upper() != "MODEL VERSION":
            continue
        result: dict[str, list[str]] = {}
        for model, raw in zip(models, row[1:]):
            alias = _alias_from_version(raw)
            if alias and alias != model.strip().lower():
                result.setdefault(model, []).append(alias)
        return result
    return {}


def _alias_from_version(raw: str) -> str:
    text = " ".join(str(raw or "").strip().lower().split())
    if not text:
        return ""
    text = text.replace(" ", "-")
    return re.sub(r"-\d{4}$", "", text)
