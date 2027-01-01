"""官方定价页适配器注册表。

``sources.json`` 里的 ``adapter`` 字段对应这里的名字。新增厂商时，能复用
``generic_document`` / ``generic_table`` / ``structured_json`` 就直接复用；页面结构
特殊（峰谷、缓存写入、多档价）再写 ``vendor_*`` 专用适配器。
"""

from __future__ import annotations

from .base import AdapterError, BaseAdapter, ParsedPrice, build_entry
from .generic_document import MarkdownTableAdapter
from .generic_table import GenericTableAdapter
from .structured_json import StructuredJsonAdapter
from .vendor_deepseek import DeepSeekAdapter
from .vendor_google import GoogleAdapter
from .vendor_kimi import KimiAdapter

_ADAPTERS: dict[str, BaseAdapter] = {
    adapter.name: adapter
    for adapter in (
        DeepSeekAdapter(),
        KimiAdapter(),
        GoogleAdapter(),
        MarkdownTableAdapter(),
        GenericTableAdapter(),
        StructuredJsonAdapter(),
    )
}


def get_adapter(name: str) -> BaseAdapter:
    try:
        return _ADAPTERS[str(name)]
    except KeyError as exc:
        raise AdapterError(f"未知的适配器：{name}") from exc


def adapter_names() -> list[str]:
    return sorted(_ADAPTERS)


__all__ = [
    "AdapterError",
    "BaseAdapter",
    "ParsedPrice",
    "build_entry",
    "get_adapter",
    "adapter_names",
]
