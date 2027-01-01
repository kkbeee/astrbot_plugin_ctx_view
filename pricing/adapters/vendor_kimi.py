"""Kimi（Moonshot AI）官方「模型推理价格说明」页解析器。

页面由 Mintlify 生成，表格是客户端组件，静态 HTML 里没有 ``<table>``，但组件
数据以 JSX 形式内嵌在页面脚本里，形状很稳定：

    rows:[[_jsx(_components.a,{href:`...`,children:`kimi-k3.1-pro`}),
           `¥13.00 / MTok`,`¥68.00 / MTok`,`¥1.30 / MTok`,
           `¥13.00 / MTok`,`¥26.00 / MTok`], ...]

列顺序由表头决定：输入、输出、缓存命中、缓存写入（5min）、缓存写入（1h）。
页面结构变化（解析不到任何行）时抛 AdapterError，不生成空目录。
"""

from __future__ import annotations

import re

from .base import AdapterError, BaseAdapter, ParsedPrice
from .html_tables import number

# 模型名后跟 5 个带反引号的价格单元格
_ROW = re.compile(
    r"children:`(kimi-[A-Za-z0-9._-]+)`\}\),"
    r"((?:`[^`]*`,?){5})"
)

# 表头里的列名顺序（网页上可能带 Tooltip 包裹），按出现顺序取
_COLUMNS = ("输入", "输出", "缓存命中", "缓存写入（5min）", "缓存写入（1h）")
_ITEMS = ("input_miss", "output", "input_hit", "cache_write_5m", "cache_write_1h")


class KimiAdapter(BaseAdapter):
    name = "vendor_kimi"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        found: dict[str, list[str]] = {}
        for match in _ROW.finditer(text):
            model = match.group(1)
            values = re.findall(r"`([^`]*)`", match.group(2))
            if len(values) != 5:
                continue
            found[model] = values
        if not found:
            raise AdapterError("Kimi 定价页里没有解析到价格表（页面结构可能变了）")

        result: list[ParsedPrice] = []
        for model, values in found.items():
            items: dict[str, dict[str, float]] = {}
            currency = "CNY"
            for item, raw in zip(_ITEMS, values):
                price = number(raw)
                if price is None:
                    continue
                if "¥" in raw or "￥" in raw or "元" in raw:
                    currency = "CNY"
                elif "$" in raw or "USD" in raw:
                    currency = "USD"
                items[item] = {"standard": price}
            if "input_miss" not in items or "output" not in items:
                continue
            result.append(
                ParsedPrice(
                    model=model,
                    prices=items,
                    currency=currency,
                    notes="Kimi 官方定价页（CNY/百万 token，含缓存写入档）",
                )
            )
        if not result:
            raise AdapterError("Kimi 定价页解析到的行里没有有效价格")
        return result

    def _columns(self, text: str) -> tuple[str, ...]:  # pragma: no cover - 文档用
        del text
        return _COLUMNS
