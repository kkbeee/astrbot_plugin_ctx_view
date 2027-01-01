"""通用正文解析器：从 Markdown 文档里的表格提取价格。

支持的文档是「模型列 + 输入价 + 输出价（+ 缓存命中 / 缓存写入）」的表格，列名用
中英文关键词识别，币种看表头（元/人民币 → CNY，$/美元/USD → USD，默认跟随
``source.currency`` 或 CNY）。用于智谱这类提供 ``.md`` 文档的厂商。

处理是保守的：

* 同一个模型出现多行（按上下文长度分档）时整条跳过，避免把第一档当成统一价；
* 价格写成「免费」按 0 处理，写成「不支持 / —」的字段视为缺省；
* 没有任何有效行时抛 AdapterError。
"""

from __future__ import annotations

import re

from .base import AdapterError, BaseAdapter, ParsedPrice
from .html_tables import number


def _cells(line: str) -> list[str]:
    text = line.strip()
    while text.startswith(">"):
        text = text[1:].strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", cell.strip()) for cell in cells if cell.strip())


def _find_col(headers: list[str], keywords: tuple[str, ...], *, exclude: tuple[str, ...] = ()) -> int | None:
    for index, header in enumerate(headers):
        text = header.lower()
        if any(word in text for word in exclude):
            continue
        if any(word in text for word in keywords):
            return index
    return None


def _price(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if any(word in text for word in ("免费", "free", "Free")):
        return 0.0
    if any(word in text for word in ("不支持", "—", "-", "N/A", "n/a")):
        return None
    return number(text)


class MarkdownTableAdapter(BaseAdapter):
    name = "generic_document"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        lines = (text or "").splitlines()
        blocks: list[list[str]] = []
        current: list[str] = []
        for line in lines:
            stripped = line.strip()
            while stripped.startswith(">"):
                stripped = stripped[1:].strip()
            if stripped.startswith("|"):
                current.append(line)
            else:
                if current:
                    blocks.append(current)
                current = []
        if current:
            blocks.append(current)

        default_currency = str(source.get("currency") or "").upper()
        seen: dict[str, dict[str, dict[str, float]]] = {}
        duplicated: set[str] = set()
        display: dict[str, str] = {}
        currencies: dict[str, str] = {}

        for block in blocks:
            if len(block) < 3:
                continue
            headers = [cell.lower() for cell in _cells(block[0])]
            if not _is_separator(_cells(block[1])):
                continue
            col_model = _find_col(headers, ("模型名称", "模型名", "model"), exclude=("版本", "version"))
            col_input = _find_col(headers, ("输入", "input"), exclude=("缓存", "cache"))
            col_output = _find_col(headers, ("输出", "output"))
            col_hit = _find_col(headers, ("缓存命中", "cache hit", "cached input", "cache read"))
            col_write = _find_col(headers, ("缓存写入", "cache write", "cache creation"))
            if col_model is None or col_input is None or col_output is None:
                continue

            header_text = " ".join(_cells(block[0]))
            currency = _currency(header_text) or default_currency or "CNY"

            for line in block[2:]:
                cells = _cells(line)
                if len(cells) <= max(col_model, col_input, col_output):
                    continue
                name = re.sub(r"<[^>]+>", "", cells[col_model]).strip()
                name = re.sub(r"^\*\*|\*\*$", "", name).strip()
                if not name:
                    continue
                items: dict[str, dict[str, float]] = {}
                input_price = _price(cells[col_input])
                output_price = _price(cells[col_output])
                if input_price is None or output_price is None:
                    continue
                items["input_miss"] = {"standard": input_price}
                items["output"] = {"standard": output_price}
                if col_hit is not None and col_hit < len(cells):
                    hit = _price(cells[col_hit])
                    if hit is not None:
                        items["input_hit"] = {"standard": hit}
                if col_write is not None and col_write < len(cells):
                    write = _price(cells[col_write])
                    if write is not None:
                        items["cache_write_5m"] = {"standard": write}
                key = name.lower()
                if key in seen:
                    duplicated.add(key)
                seen[key] = items
                display[key] = name
                currencies[key] = currency

        result: list[ParsedPrice] = []
        for key, items in seen.items():
            if key in duplicated:
                continue
            result.append(
                ParsedPrice(
                    model=key,
                    display_name=display.get(key) or key,
                    prices=items,
                    currency=currencies.get(key, default_currency or "CNY"),
                )
            )
        if not result:
            raise AdapterError("文档里没有解析到按 token 计价的模型表格")
        return result


def _currency(text: str) -> str | None:
    lowered = str(text or "").lower()
    if "$" in lowered or "美元" in lowered or "usd" in lowered:
        return "USD"
    if "¥" in lowered or "￥" in lowered or "元" in lowered or "人民币" in lowered or "cny" in lowered:
        return "CNY"
    return None
