"""官方结构化数据（JSON）价格解析器。

个别厂商会把模型价格放在公开 JSON 或 API 的模型目录里。这类来源在
``sources.json`` 里用 ``json`` 字段描述取值路径::

    "json": {
      "items_path": "data.models",
      "fields": {
        "model": "id",
        "input_miss": "pricing.input",
        "input_hit": "pricing.cached_input",
        "output": "pricing.output",
        "currency": "currency",
        "unit_tokens": "pricing.unit_tokens"
      }
    }

``items_path`` 留空表示顶层就是数组。取不到的字段跳过，缺输入 / 输出价的条目忽略。
"""

from __future__ import annotations

import json
from typing import Any

from .base import AdapterError, BaseAdapter, ParsedPrice


def _pick(data: Any, path: str) -> Any:
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            current = current[index] if index < len(current) else None
        else:
            return None
        if current is None:
            return None
    return current


class StructuredJsonAdapter(BaseAdapter):
    name = "structured_json"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise AdapterError(f"官方 JSON 解析失败：{exc}") from exc
        spec = source.get("json") or {}
        items = _pick(data, str(spec.get("items_path") or ""))
        if not isinstance(items, list):
            raise AdapterError("json.items_path 指向的不是数组")
        fields = spec.get("fields") or {}
        default_currency = str(source.get("currency") or "USD").upper()
        result: list[ParsedPrice] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model = _pick(item, str(fields.get("model") or "model"))
            input_price = _pick(item, str(fields.get("input_miss") or "input"))
            output_price = _pick(item, str(fields.get("output") or "output"))
            if not model or input_price is None or output_price is None:
                continue
            prices: dict[str, dict[str, float]] = {}
            try:
                prices["input_miss"] = {"standard": float(input_price)}
                prices["output"] = {"standard": float(output_price)}
                hit = _pick(item, str(fields.get("input_hit") or "input_hit"))
                if hit is not None:
                    prices["input_hit"] = {"standard": float(hit)}
                write = _pick(item, str(fields.get("cache_write_5m") or "cache_write_5m"))
                if write is not None:
                    prices["cache_write_5m"] = {"standard": float(write)}
            except (TypeError, ValueError):
                continue
            currency = str(
                _pick(item, str(fields.get("currency") or "currency"))
                or default_currency
            ).upper()
            result.append(
                ParsedPrice(
                    model=str(model).strip(),
                    prices=prices,
                    currency=currency,
                )
            )
        if not result:
            raise AdapterError("官方 JSON 里没有解析到有效模型价格")
        return result
