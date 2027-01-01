"""适配器基类与解析结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import schema


class AdapterError(Exception):
    """官方页面解析失败或结果不可信。"""


@dataclass
class ParsedPrice:
    """一家厂商从官方页面解析出来的一条模型价格。"""

    model: str
    prices: dict[str, dict[str, float]]
    currency: str
    aliases: list[str] = field(default_factory=list)
    display_name: str = ""
    peak_rule: dict | None = None
    next_prices: dict | None = None
    effective_at: str | None = None
    notes: str = ""
    provider: str | None = None


class BaseAdapter:
    """官方价格页解析器接口。

    ``parse(text, source)`` 接收官方页面的原始文本，返回 ParsedPrice 列表；
    解析失败或结构变化时抛 AdapterError，不能返回空壳或零价格。
    """

    name = "base"

    def parse(self, text: str, source: dict) -> list[ParsedPrice]:  # pragma: no cover - 接口
        raise NotImplementedError


def source_url(source: dict) -> str:
    urls = source.get("pricing_urls") or []
    return str(urls[0]) if urls else ""


def build_entry(
    parsed: ParsedPrice,
    source: dict,
    *,
    fetched_at: str,
    parser_version: str,
    url: str | None = None,
) -> dict:
    """把解析结果补全成目录里的一条完整记录（已校验、已归一化）。"""
    entry: dict[str, Any] = {
        "provider": (parsed.provider or source.get("provider") or "").strip().lower(),
        "channel": "official",
        "model": parsed.model,
        "display_name": parsed.display_name or parsed.model,
        "aliases": list(parsed.aliases or []),
        "currency": parsed.currency,
        "unit_tokens": schema.DEFAULT_UNIT_TOKENS,
        "prices": parsed.prices,
        "source_url": url or source_url(source),
        "source_type": source.get("source_kind") or "official_web",
        "fetched_at": fetched_at,
        "parser_version": parser_version,
        "status": "active",
        "locked": False,
    }
    if parsed.peak_rule:
        entry["peak_rule"] = parsed.peak_rule
    if parsed.next_prices:
        entry["next_prices"] = parsed.next_prices
        entry["effective_at"] = parsed.effective_at
    if parsed.notes:
        entry["note"] = parsed.notes
    entry = schema.normalize_entry(entry)
    entry["content_hash"] = schema.content_hash(entry)
    return entry
