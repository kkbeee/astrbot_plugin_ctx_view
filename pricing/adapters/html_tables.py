"""用标准库从 HTML 里取表格与文本的小工具（适配器共用）。"""

from __future__ import annotations

import re
from html.parser import HTMLParser


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[dict] = []
        self._nested = 0
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ARG002
        tag = tag.lower()
        if tag == "table":
            if self._stack:
                self._nested += 1
                return
            self._stack.append({"rows": [], "row": None})
        elif tag == "tr" and self._stack and not self._nested:
            self._stack[-1]["row"] = []
        elif tag in ("td", "th") and self._stack and not self._nested:
            if self._stack[-1]["row"] is None:
                self._stack[-1]["row"] = []
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "table":
            if self._nested:
                self._nested -= 1
                return
            if self._stack:
                table = self._stack.pop()
                rows = [row for row in table["rows"] if row]
                if rows:
                    self.tables.append(rows)
            self._cell = None
        elif tag == "tr" and self._stack and not self._nested:
            row = self._stack[-1].get("row")
            if row:
                self._stack[-1]["rows"].append(
                    [_clean_cell(cell) for cell in row]
                )
            self._stack[-1]["row"] = None
        elif tag in ("td", "th") and self._stack and not self._nested:
            row = self._stack[-1].get("row")
            if row is not None and self._cell is not None:
                row.append("".join(self._cell))
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None and not self._nested:
            self._cell.append(data)


def _clean_cell(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def html_tables(text: str) -> list[list[list[str]]]:
    """返回 ``[表][行][单元格]``，单元格文本已压掉多余空白。"""
    parser = _TableParser()
    try:
        parser.feed(text or "")
        parser.close()
    except Exception:  # noqa: BLE001 - 畸形 HTML 时返回已解析的部分
        pass
    return parser.tables


def strip_tags(text: str) -> str:
    """粗略去标签 + 去 script/style，用于在正文里找脚注。"""
    pattern = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
    cleaned = pattern.sub(" ", text or "")
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return " ".join(cleaned.split())


class _TextParser(HTMLParser):
    """只取可见文本（跳过 script/style 的内容）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ARG002
        if tag.lower() in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def visible_text(text: str) -> str:
    """HTML 的可见文本；不解析脚本与样式。"""
    parser = _TextParser()
    try:
        parser.feed(text or "")
        parser.close()
    except Exception:  # noqa: BLE001
        pass
    return " ".join(" ".join(parser.parts).split())


def visible_text_with_tables(text: str) -> str:
    """可见文本，但保留 ``<table>…</table>`` 结构。

    有些页面（例如 Google 的定价文档）的表格是真正的 HTML 元素，直接取文本会把
    表格拍平；另一些页面（早先的同一页面）把表格实体转义后放在正文里，取文本后
    才变成 ``<table>`` 文本。这里先把真表格换成占位符、取文本后再还原，两种形态
    都能交给后面的 ``<table>…</table>`` 提取逻辑处理。
    """
    tables: list[str] = []

    def stash(match: re.Match) -> str:
        tables.append(match.group(0))
        return f" @@TABLE{len(tables) - 1}@@ "

    stashed = re.sub(
        r"<table\b[^>]*>.*?</table>", stash, text or "", flags=re.IGNORECASE | re.DOTALL
    )
    visible = visible_text(stashed)
    for index, table in enumerate(tables):
        visible = visible.replace(f"@@TABLE{index}@@", table)
    return visible


def strip_footnote(name: str) -> str:
    """去掉模型名后面的脚注标记，如 ``deepseek-flash(1)`` → ``deepseek-flash``。"""
    return re.sub(r"\s*[（(]\s*\d+\s*[）)]\s*$", "", str(name or "").strip())


def number(value: object) -> float | None:
    """从 ``$0.30``、``¥2.00 / MTok``、``0.3`` 这类文本里取第一个数字。"""
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", str(value or ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def money_values(text: str) -> list[float]:
    return [
        float(match.replace(",", ""))
        for match in re.findall(r"[-+]?\d[\d,]*(?:\.\d+)?", str(text or ""))
    ]
