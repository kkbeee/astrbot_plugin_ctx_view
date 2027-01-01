"""价格目录的存取：内置快照、本地有效目录、候选变更、历史版本与手工价。

目录文件都在插件自己的数据目录（``data/plugin_data/<插件名>/``）里，不碰
AstrBot 的数据库。读写都先写临时文件再 ``os.replace``，进程中途被杀也不会留下
半个 JSON 文件。

    price_catalog.json     当前有效目录（没有同步过时等于内置快照）
    versions/<版本>.json   每次发布的完整快照，保留最近 N 个，用于回滚
    price_candidates.json  待确认的新模型 / 调价
    price_history.jsonl    追加式审计记录
    manual_prices.json     手工价与锁定
    sync_status.json       各官方来源的最近同步状态
    pending_models.json    实际调用出现、本地目录还没有的模型
    price_cache/           官方页面抓取缓存
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import schema
from .matcher import CatalogIndex

SOURCES_FILENAME = "sources.json"


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _atomic_write(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def load_sources(path: Path | None = None) -> list[dict]:
    """读官方来源注册表，返回启用的与未启用的全部条目。"""
    path = Path(path) if path else Path(__file__).with_name(SOURCES_FILENAME)
    data = _read_json(path, {}) or {}
    items = data.get("providers") if isinstance(data, dict) else data
    return [item for item in (items or []) if isinstance(item, dict) and item.get("provider")]


class CatalogStore:
    """插件数据目录里的价格目录与相关状态。"""

    def __init__(
        self,
        data_dir: str | Path,
        builtin_path: str | Path | None = None,
        *,
        keep_versions: int = 10,
    ):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.builtin_path = (
            Path(builtin_path)
            if builtin_path
            else Path(__file__).with_name("builtin_catalog.json")
        )
        self.keep_versions = max(1, int(keep_versions or 10))
        self.lock = threading.RLock()
        self._builtin: dict | None = None

    # ------------------------------------------------------------- 路径
    @property
    def catalog_file(self) -> Path:
        return self.dir / "price_catalog.json"

    @property
    def candidates_file(self) -> Path:
        return self.dir / "price_candidates.json"

    @property
    def versions_dir(self) -> Path:
        return self.dir / "versions"

    @property
    def history_file(self) -> Path:
        return self.dir / "price_history.jsonl"

    @property
    def manual_file(self) -> Path:
        return self.dir / "manual_prices.json"

    @property
    def status_file(self) -> Path:
        return self.dir / "sync_status.json"

    @property
    def pending_file(self) -> Path:
        return self.dir / "pending_models.json"

    @property
    def cache_dir(self) -> Path:
        return self.dir / "price_cache"

    # ------------------------------------------------------------- 内置快照
    def builtin(self) -> dict:
        with self.lock:
            if self._builtin is None:
                data = _read_json(self.builtin_path, {}) or {}
                entries = [e for e in data.get("entries") or [] if isinstance(e, dict)]
                self._builtin = {"meta": data.get("meta") or {}, "entries": entries}
            return self._builtin

    def builtin_meta(self) -> dict:
        meta = dict(self.builtin().get("meta") or {})
        meta.setdefault("catalog_version", "builtin")
        meta["source"] = "builtin"
        return meta

    # ------------------------------------------------------------- 有效目录
    def effective(self) -> dict:
        with self.lock:
            data = _read_json(self.catalog_file, None)
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                meta = dict(data.get("meta") or {})
                meta.setdefault("catalog_version", self.builtin_meta().get("catalog_version"))
                meta["source"] = "local"
                entries = list(data["entries"])
                builtin_aliases = {
                    schema.entry_key(entry): schema.normalize_aliases(entry.get("aliases"))
                    for entry in self.builtin().get("entries") or []
                    if entry.get("aliases")
                }
                if builtin_aliases:
                    merged_entries: list[dict] = []
                    for entry in entries:
                        extras = builtin_aliases.get(schema.entry_key(entry))
                        if extras:
                            current = list(entry.get("aliases") or [])
                            seen = {str(item).lower() for item in current}
                            missing = [alias for alias in extras if alias.lower() not in seen]
                            if missing:
                                entry = dict(entry)
                                entry["aliases"] = current + missing
                        merged_entries.append(entry)
                    entries = merged_entries
                return {"meta": meta, "entries": entries}
            base = self.builtin()
            meta = dict(base.get("meta") or {})
            meta["source"] = "builtin"
            return {"meta": meta, "entries": list(base.get("entries") or [])}

    def entries(self) -> list[dict]:
        return self.effective().get("entries") or []

    def index(self) -> CatalogIndex:
        return CatalogIndex(self.entries())

    def meta(self) -> dict:
        meta = dict(self.effective().get("meta") or {})
        meta["builtin_version"] = self.builtin_meta().get("catalog_version")
        meta["has_local_catalog"] = self.catalog_file.is_file()
        return meta

    # ------------------------------------------------------------- 发布 / 版本
    def _next_version(self, previous: str | None) -> str:
        today = date.today().strftime("%Y.%m.%d")
        counter = 0
        if previous and previous.startswith(today + "."):
            try:
                counter = int(str(previous).rsplit(".", 1)[-1])
            except ValueError:
                counter = 0
        # 内置快照可能已经占用了当天的号，别撞上
        while (self.versions_dir / f"{today}.{counter + 1}.json").exists():
            counter += 1
        return f"{today}.{counter + 1}"

    def publish(
        self,
        entries: list[dict],
        *,
        reason: str = "sync",
        extra_meta: dict | None = None,
        version: str | None = None,
    ) -> dict:
        """写入一条新的有效目录并留一份版本快照。"""
        with self.lock:
            entries = [schema.normalize_entry(entry) for entry in entries]
            previous = self.effective().get("meta") or {}
            previous_version = previous.get("catalog_version")
            meta = {
                "catalog_version": version or self._next_version(previous_version),
                "generated_at": schema.now_iso(),
                "schema_version": schema.SCHEMA_VERSION,
                "providers_total": len(
                    {str(e.get("provider") or "") for e in entries if e.get("provider")}
                ),
                "models_total": len(entries),
                "previous_version": previous_version,
                "reason": reason,
            }
            meta.update(extra_meta or {})
            data = {"meta": meta, "entries": entries}
            self.versions_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.versions_dir / f"{meta['catalog_version']}.json", data)
            _atomic_write(self.catalog_file, data)
            self._prune_versions()
            self._append_history(
                {
                    "at": meta["generated_at"],
                    "event": "publish",
                    "version": meta["catalog_version"],
                    "reason": reason,
                    "models": meta["models_total"],
                    "providers": meta["providers_total"],
                }
            )
            return meta

    def _prune_versions(self) -> None:
        files = sorted(
            self.versions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for old in files[self.keep_versions :]:
            try:
                old.unlink()
            except OSError:
                pass

    def versions(self) -> list[dict]:
        result: list[dict] = []
        if not self.versions_dir.is_dir():
            return result
        for path in sorted(
            self.versions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        ):
            data = _read_json(path, {}) or {}
            meta = data.get("meta") or {}
            result.append(
                {
                    "version": meta.get("catalog_version") or path.stem,
                    "generated_at": meta.get("generated_at"),
                    "models": meta.get("models_total", len(data.get("entries") or [])),
                    "reason": meta.get("reason"),
                    "is_current": False,
                }
            )
        current = self.meta().get("catalog_version")
        for item in result:
            item["is_current"] = item["version"] == current
        return result

    def rollback(self, version: str) -> tuple[bool, str]:
        """把有效目录换回某个历史快照（会记成一次新发布，旧快照保留）。"""
        with self.lock:
            source = self.versions_dir / f"{version}.json"
            data = _read_json(source, None)
            if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
                return False, f"找不到版本 {version}"
            current = self.meta()
            new_version = self._next_version(current.get("catalog_version"))
            meta = dict(data.get("meta") or {})
            meta["catalog_version"] = new_version
            meta["generated_at"] = schema.now_iso()
            meta["previous_version"] = current.get("catalog_version")
            meta["reason"] = f"rollback:{version}"
            meta["rolled_back_from"] = version
            self.publish(
                data.get("entries") or [],
                reason=meta["reason"],
                extra_meta={"rolled_back_from": version},
                version=new_version,
            )
            self._append_history(
                {
                    "at": schema.now_iso(),
                    "event": "rollback",
                    "from_version": current.get("catalog_version"),
                    "to_version": version,
                    "new_version": new_version,
                }
            )
            return True, new_version

    # ------------------------------------------------------------- 历史
    def _append_history(self, event: dict) -> None:
        try:
            with open(self.history_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def history(self, limit: int = 50) -> list[dict]:
        if not self.history_file.is_file():
            return []
        try:
            lines = self.history_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        result: list[dict] = []
        for line in lines[-max(1, int(limit)) :]:
            try:
                result.append(json.loads(line))
            except ValueError:
                continue
        return result

    # ------------------------------------------------------------- 候选变更
    def candidates(self) -> list[dict]:
        with self.lock:
            data = _read_json(self.candidates_file, {}) or {}
            items = data.get("items") if isinstance(data, dict) else data
            return [item for item in (items or []) if isinstance(item, dict)]

    def _save_candidates(self, items: list[dict]) -> None:
        with self.lock:
            next_id = max([int(i.get("id", 0)) for i in items] + [0]) + 1
            _atomic_write(
                self.candidates_file,
                {"next_id": next_id, "items": items},
            )

    def add_candidates(self, items: list[dict]) -> list[int]:
        """追加候选；已经存在的同模型同变更不重复记。"""
        with self.lock:
            current = self.candidates()
            signatures = {
                self._candidate_signature(item) for item in current
            }
            next_id = 1
            for item in current:
                next_id = max(next_id, int(item.get("id", 0)) + 1)
            added: list[int] = []
            for item in items:
                signature = self._candidate_signature(item)
                if signature in signatures:
                    continue
                signatures.add(signature)
                record = dict(item)
                record["id"] = next_id
                record.setdefault("created_at", schema.now_iso())
                next_id += 1
                current.append(record)
                added.append(record["id"])
            if added:
                self._save_candidates(current)
            return added

    @staticmethod
    def _candidate_signature(item: dict) -> str:
        payload = {
            "kind": item.get("kind"),
            "provider": item.get("provider"),
            "model": item.get("model"),
            "new": item.get("new"),
            "changes": item.get("changes"),
        }
        return schema.canonical_json(payload)

    def _find_candidate(self, items: list[dict], candidate_id: int) -> dict | None:
        for item in items:
            if int(item.get("id", 0)) == int(candidate_id):
                return item
        return None

    def apply_candidate(self, candidate_id: int) -> tuple[bool, str]:
        """应用一条候选：新模型追加或已有模型替换，然后发布新版本。"""
        with self.lock:
            items = self.candidates()
            target = self._find_candidate(items, candidate_id)
            if target is None:
                return False, f"找不到待确认项 {candidate_id}"
            new_entry = target.get("new")
            if not isinstance(new_entry, dict):
                return False, "候选里没有可应用的价格"
            errors = schema.validate_entry(new_entry)
            if errors:
                return False, "候选价格不合法：" + "；".join(errors)
            new_entry = schema.normalize_entry(new_entry)
            entries = [schema.normalize_entry(e) for e in self.effective().get("entries") or []]
            key = schema.entry_key(new_entry)
            replaced = False
            for index, entry in enumerate(entries):
                if schema.entry_key(entry) == key:
                    entries[index] = new_entry
                    replaced = True
                    break
            if not replaced:
                entries.append(new_entry)
            meta = self.publish(
                entries,
                reason=f"apply_candidate:{candidate_id}",
                extra_meta={"applied_candidate": candidate_id, "applied_model": key},
            )
            items = [item for item in items if int(item.get("id", 0)) != int(candidate_id)]
            self._save_candidates(items)
            self._append_history(
                {
                    "at": schema.now_iso(),
                    "event": "apply_candidate",
                    "candidate_id": candidate_id,
                    "model": key,
                    "version": meta.get("catalog_version"),
                }
            )
            return True, meta.get("catalog_version") or ""

    def ignore_candidate(self, candidate_id: int) -> tuple[bool, str]:
        with self.lock:
            items = self.candidates()
            target = self._find_candidate(items, candidate_id)
            if target is None:
                return False, f"找不到待确认项 {candidate_id}"
            items = [item for item in items if int(item.get("id", 0)) != int(candidate_id)]
            self._save_candidates(items)
            self._append_history(
                {
                    "at": schema.now_iso(),
                    "event": "ignore_candidate",
                    "candidate_id": candidate_id,
                    "model": f"{target.get('provider')}:{target.get('model')}",
                }
            )
            return True, "已忽略"

    # ------------------------------------------------------------- 手工价
    def manual_items(self) -> list[dict]:
        with self.lock:
            data = _read_json(self.manual_file, {}) or {}
            items = data.get("items") if isinstance(data, dict) else data
            return [item for item in (items or []) if isinstance(item, dict)]

    def save_manual_items(self, items: list[dict]) -> None:
        with self.lock:
            _atomic_write(self.manual_file, {"items": items})

    def set_manual(self, key: str, item: dict | None, *, event: str = "manual") -> dict | None:
        """写入/删除一条手工价，key 形如 ``model`` 或 ``provider_id|model``。"""
        with self.lock:
            items = self.manual_items()
            key_text = str(key or "").strip()
            items = [i for i in items if str(i.get("id") or "") != key_text]
            if item is not None:
                record = dict(item)
                record["id"] = key_text
                record.setdefault("updated_at", schema.now_iso())
                items.append(record)
            self.save_manual_items(items)
            self._append_history(
                {
                    "at": schema.now_iso(),
                    "event": event,
                    "key": key_text,
                    "locked": bool((item or {}).get("locked")) if item else None,
                }
            )
            return item

    def update_manual(self, key: str, **fields: Any) -> dict | None:
        with self.lock:
            items = self.manual_items()
            for item in items:
                if str(item.get("id") or "") == str(key):
                    item.update(fields)
                    item["updated_at"] = schema.now_iso()
                    self.save_manual_items(items)
                    self._append_history(
                        {"at": schema.now_iso(), "event": "manual_update", "key": str(key),
                         "fields": sorted(fields)}
                    )
                    return item
            return None

    # ------------------------------------------------------------- 同步状态
    def sync_status(self) -> dict:
        with self.lock:
            data = _read_json(self.status_file, {}) or {}
            if not isinstance(data, dict):
                data = {}
            data.setdefault("sources", {})
            return data

    def update_sync_status(self, provider: str, **fields: Any) -> None:
        with self.lock:
            data = self.sync_status()
            current = dict(data["sources"].get(provider) or {})
            current.update(fields)
            current["updated_at"] = schema.now_iso()
            data["sources"][provider] = current
            _atomic_write(self.status_file, data)

    def set_sync_run(self, summary: dict) -> None:
        with self.lock:
            data = self.sync_status()
            data["last_run_at"] = schema.now_iso()
            data["last_result"] = summary
            _atomic_write(self.status_file, data)

    # ------------------------------------------------------------- 待补价模型
    def pending_models(self) -> list[dict]:
        with self.lock:
            data = _read_json(self.pending_file, {}) or {}
            items = data.get("items") if isinstance(data, dict) else data
            return [item for item in (items or []) if isinstance(item, dict)]

    def save_pending_models(self, items: list[dict]) -> None:
        with self.lock:
            _atomic_write(self.pending_file, {"items": items})

    def upsert_pending(self, observed: list[dict]) -> int:
        """把「实际调用过、但目录里没有」的模型登记进补价队列。"""
        with self.lock:
            items = self.pending_models()
            known = {
                (str(i.get("model_raw") or "").lower(), str(i.get("provider_hint") or "").lower())
                for i in items
            }
            created = 0
            for entry in observed:
                model_raw = str(entry.get("model_raw") or "").strip()
                if not model_raw:
                    continue
                provider_hint = str(entry.get("provider_hint") or "").strip()
                signature = (model_raw.lower(), provider_hint.lower())
                if signature in known:
                    continue
                known.add(signature)
                items.append(
                    {
                        "model_raw": model_raw,
                        "provider_hint": provider_hint,
                        "base_url_host": str(entry.get("base_url_host") or ""),
                        "first_seen_at": schema.now_iso(),
                        "status": "pending",
                        "attempts": 0,
                        "next_retry_at": None,
                        "match_confidence": 0,
                        "candidate_source": None,
                    }
                )
                created += 1
            if created:
                self.save_pending_models(items)
            return created

    def mark_pending(self, model_raw: str, provider_hint: str, **fields: Any) -> None:
        with self.lock:
            items = self.pending_models()
            for item in items:
                if (
                    str(item.get("model_raw") or "").lower() == model_raw.lower()
                    and str(item.get("provider_hint") or "").lower() == provider_hint.lower()
                ):
                    item.update(fields)
                    break
            self.save_pending_models(items)

    def clear_pending(self, keep: set[tuple[str, str]] | None = None) -> int:
        """删掉已经能匹配到目录的待补价条目（也支持按集合保留）。"""
        with self.lock:
            items = self.pending_models()
            if keep is None:
                removed = len(items)
                items = []
            else:
                before = len(items)
                items = [
                    i
                    for i in items
                    if (str(i.get("model_raw") or "").lower(), str(i.get("provider_hint") or "").lower())
                    in keep
                ]
                removed = before - len(items)
            if removed:
                self.save_pending_models(items)
            return removed

    # ------------------------------------------------------------- 元数据
    def status_summary(self) -> dict:
        """给面板用的目录概况。"""
        data = self.effective()
        meta = dict(data.get("meta") or {})
        meta["builtin_version"] = self.builtin_meta().get("catalog_version")
        meta["has_local_catalog"] = self.catalog_file.is_file()
        meta["models_total"] = len(data.get("entries") or [])
        meta["providers_total"] = len(
            {str(e.get("provider") or "") for e in data.get("entries") or []}
        )
        meta["candidates"] = len(self.candidates())
        meta["pending_models"] = len(self.pending_models())
        return meta


def is_iso_date(value: Any) -> bool:
    try:
        datetime.strptime(str(value), "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False
