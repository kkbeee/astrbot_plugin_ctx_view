"""模型名匹配：把数据库里的 ``provider_model`` 匹配到官方目录里的计费模型。

匹配分两层：

1. **已知官方厂商**（由 Base URL 主机名确认）时，只在这个厂商的目录里找，
   依次尝试精确名、官方别名、去掉渠道前缀后的名字；
2. **渠道未知**时，在全量目录里找；有多个不同候选就返回 ``ambiguous``，不猜。

匹配只回答「对应哪条官方记录」，是否自动计价由 ``price_book`` 按渠道决定。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import schema

# 别名与模型名在匹配时统一小写、去首尾空白；别把 "models/" 前缀当成模型名的一部分
_STRIP_PREFIXES = ("models/",)


@dataclass
class MatchResult:
    entry: dict | None = None
    kind: str = "none"  # exact / alias / prefix / none / ambiguous
    confidence: float = 0.0
    reason: str = ""
    ambiguous: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.entry is not None


def normalize_model(name: Any) -> str:
    """模型名归一化：去空白、小写、去掉 ``models/`` 前缀。"""
    text = " ".join(str(name or "").strip().lower().split())
    for prefix in _STRIP_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text


def _leaf(name: str) -> str:
    """``vendor/model`` 取最后一段；没有斜杠时原样返回。"""
    if "/" not in name:
        return name
    return name.rsplit("/", 1)[-1].strip()


class CatalogIndex:
    """把目录条目建成便于查询的索引。"""

    def __init__(self, entries: list[dict]):
        self.entries: list[dict] = []
        self._by_model: dict[str, dict[str, dict]] = {}
        self._by_alias: dict[str, dict[str, dict]] = {}
        self._global_model: dict[str, list[dict]] = {}
        self._global_alias: dict[str, list[dict]] = {}
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            provider = str(entry.get("provider") or "").strip().lower()
            model = normalize_model(entry.get("model"))
            if not provider or not model:
                continue
            self.entries.append(entry)
            self._by_model.setdefault(provider, {})[model] = entry
            self._global_model.setdefault(model, []).append(entry)
            for alias in entry.get("aliases") or []:
                alias_key = normalize_model(alias)
                if not alias_key or alias_key == model:
                    continue
                self._by_alias.setdefault(provider, {})[alias_key] = entry
                self._global_alias.setdefault(alias_key, []).append(entry)
        # 同一模型被多个厂商列出时，全局匹配要能看出来是歧义
        self._global_model = {
            key: _dedupe(items) for key, items in self._global_model.items()
        }
        self._global_alias = {
            key: _dedupe(items) for key, items in self._global_alias.items()
        }

    # -------------------------------------------------------------- 查询
    def lookup(self, provider: str, model: str) -> dict | None:
        provider_key = str(provider or "").strip().lower()
        return self._by_model.get(provider_key, {}).get(normalize_model(model))

    def providers(self) -> list[str]:
        return sorted({str(e.get("provider") or "") for e in self.entries})

    def match(self, model_raw: str, vendor: str | None = None) -> MatchResult:
        """在官方目录里匹配一个请求模型名。"""
        name = normalize_model(model_raw)
        if not name:
            return MatchResult(reason="模型名为空")
        if vendor:
            provider = vendor.strip().lower()
            entry = self._by_model.get(provider, {}).get(name)
            if entry is not None:
                return MatchResult(entry, "exact", 1.0, f"{provider} 官方模型名精确匹配")
            entry = self._by_alias.get(provider, {}).get(name)
            if entry is not None:
                return MatchResult(entry, "alias", 0.95, f"{provider} 官方别名匹配")
            leaf = _leaf(name)
            if leaf != name:
                entry = self._by_model.get(provider, {}).get(leaf)
                if entry is not None:
                    return MatchResult(entry, "prefix", 0.8, "去掉前缀后匹配厂商模型名")
                entry = self._by_alias.get(provider, {}).get(leaf)
                if entry is not None:
                    return MatchResult(entry, "prefix", 0.75, "去掉前缀后匹配厂商别名")
            other = self._global_match(name)
            if other.entry is not None:
                return MatchResult(
                    None,
                    "none",
                    0.0,
                    f"该模型名在计划外的厂商 {other.entry.get('provider')} 目录里，"
                    "当前渠道不是那个厂商的官方 API，不自动套价",
                )
            return MatchResult(reason=f"{provider} 官方目录里没有这个模型")
        return self._global_match(name)

    def _global_match(self, name: str) -> MatchResult:
        entries = self._global_model.get(name)
        if entries:
            return self._from_candidates(entries, "exact", 0.9, "模型名在全量目录里唯一匹配")
        finished = set()
        for item in self._global_alias.get(name) or []:
            finished.add(schema.entry_key(item))
        entries = self._global_alias.get(name)
        if entries:
            return self._from_candidates(entries, "alias", 0.85, "官方别名在全量目录里匹配")
        leaf = _leaf(name)
        if leaf != name:
            entries = self._global_model.get(leaf) or self._global_alias.get(leaf)
            if entries:
                return self._from_candidates(
                    entries, "prefix", 0.6, "去掉渠道前缀后在目录里匹配"
                )
        return MatchResult(reason="目录里没有这个模型")

    @staticmethod
    def _from_candidates(
        entries: list[dict], kind: str, confidence: float, reason: str
    ) -> MatchResult:
        unique = _dedupe(entries)
        if len(unique) == 1:
            return MatchResult(unique[0], kind, confidence, reason)
        return MatchResult(
            kind="ambiguous",
            confidence=0.0,
            reason="多个厂商拥有同名模型，无法唯一确定",
            ambiguous=tuple(schema.entry_key(item) for item in unique),
        )


def _dedupe(entries: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for entry in entries:
        seen.setdefault(schema.entry_key(entry), entry)
    return list(seen.values())


def find_entry(entries: list[dict], provider: str, model: str) -> dict | None:
    """按 provider + model（忽略大小写）找条目。"""
    target = (provider.strip().lower(), normalize_model(model))
    for entry in entries:
        if (
            str(entry.get("provider") or "").strip().lower() == target[0]
            and normalize_model(entry.get("model")) == target[1]
        ):
            return entry
    return None
