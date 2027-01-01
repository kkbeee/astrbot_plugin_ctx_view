"""官方价格同步：抓取 → 解析 → Schema 校验 → 与当前目录比对 → 生成候选/发布。

同步只读公开定价页，不携带任何 API Key、会话或用量数据；每次只发有限次请求，
有超时和重试。同步失败时保留上一版目录，不影响记账与聊天。

变更处理：

* 新模型且本地没有价格：按配置自动填充（默认）或进候选；
* 已有模型价格变化：默认进候选，用户确认后才生效；
* 变化幅度超过 ``review_threshold``（默认 10%）无论配置如何都进候选；
* 官方页面不再列出的模型：标记 ``possibly_offline``，不删除；
* 连续解析失败达到 3 次的来源：暂停自动同步，手动同步成功后恢复。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import schema
from .adapters import AdapterError, build_entry, get_adapter
from .catalog import CatalogStore, load_sources
from .matcher import normalize_model

USER_AGENT = "astrbot-plugin-ctx-view/1.5 (+https://github.com/kkbeee/astrbot_plugin_ctx_view)"

# 失败多少次后暂停该来源的自动同步
MAX_ERROR_STREAK = 3


class FetchError(Exception):
    pass


def _clean_url(url: str) -> str:
    return str(url or "").strip()


def _cache_file(cache_dir: Path | None, url: str) -> Path | None:
    if not cache_dir:
        return None
    return Path(cache_dir) / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def _read_cache(path: Path | None) -> dict:
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def mark_cache_applied(url: str, cache_dir: Path | None) -> None:
    """一个来源完整处理完（写入候选/发布目录）后，把它的抓取缓存标成 applied。

    只有 applied 的缓存才能让下一次抓取走「内容未变、跳过解析」的快路径：如果上一轮
    在发布前失败（比如别的来源卡住），缓存仍是未应用状态，下一轮会重新解析。
    """
    path = _cache_file(cache_dir, url)
    data = _read_cache(path)
    if not data or not path:
        return
    data["applied"] = True
    data["applied_at"] = schema.now_iso()
    try:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def fetch_text(
    url: str,
    *,
    timeout: float = 15,
    retries: int = 2,
    cache_dir: Path | None = None,
) -> tuple[str | None, dict]:
    """抓取一个 URL。

    - 缓存里已应用（``applied``）且内容哈希没变、或 304：返回 (None, unchanged)；
    - 内容变了或上次没有应用成功：返回正文，并把缓存标成未应用；
    - 网络失败：有限重试后抛 FetchError。
    """
    url = _clean_url(url)
    if not url:
        raise FetchError("没有可抓取的地址")
    cache_file = _cache_file(cache_dir, url)
    cached = _read_cache(cache_file)
    applied = bool(cached.get("applied"))
    attempts = max(1, int(retries) + 1)
    last_error: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html, text/markdown, application/json;q=0.9, */*;q=0.5",
            },
        )
        if applied and cached.get("etag"):
            request.add_header("If-None-Match", str(cached["etag"]))
        if applied and cached.get("last_modified"):
            request.add_header("If-Modified-Since", str(cached["last_modified"]))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                headers = {key.lower(): value for key, value in response.headers.items()}
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and applied:
                return None, {"unchanged": True, "status": 304}
            last_error = exc
            if exc.code != 304 and exc.code < 500 and exc.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        else:
            charset = "utf-8"
            content_type = headers.get("content-type", "")
            if "charset=" in content_type:
                charset = content_type.split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
            try:
                text = raw.decode(charset, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            digest = hashlib.sha256(raw).hexdigest()
            if applied and cached.get("hash") == digest:
                return None, {"unchanged": True, "status": 200, "hash": digest}
            if cache_file:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                try:
                    cache_file.write_text(
                        json.dumps(
                            {
                                "url": url,
                                "hash": digest,
                                "etag": headers.get("etag"),
                                "last_modified": headers.get("last-modified"),
                                "fetched_at": schema.now_iso(),
                                "applied": False,
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
            return text, {"unchanged": False, "status": 200, "hash": digest}
        if attempt + 1 < attempts:
            time.sleep(0.5 * (attempt + 1))
    raise FetchError(f"抓取失败：{type(last_error).__name__}: {last_error}")


# ------------------------------------------------------------------ 比较


def fetch_with_deadline(
    fetcher: Callable[..., tuple[str | None, dict]],
    url: str,
    *,
    timeout: float,
    retries: int,
    cache_dir: Path | None = None,
    hard_timeout: float | None = None,
) -> tuple[str | None, dict]:
    """在后台线程里抓取，超过硬超时就放弃，保证同步不会卡在某个来源上。

    ``urlopen`` 的 timeout 不覆盖 DNS 解析；网络环境不好时单次抓取可能远超预期。
    这里用一个 daemon 线程兜底：超时后把该来源记为失败、继续下一个来源；卡住的
    线程不会被杀掉，但它不再占用同步流程。
    """
    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result["value"] = fetcher(url, timeout=timeout, retries=retries, cache_dir=cache_dir)
        except BaseException as exc:  # noqa: BLE001 - 原样交回主线程处理
            result["error"] = exc

    thread = threading.Thread(target=worker, name="model-ledger-fetch", daemon=True)
    thread.start()
    deadline = hard_timeout if hard_timeout is not None else max(3.0, float(timeout) * (max(0, int(retries)) + 1) + 5.0)
    thread.join(max(0.5, float(deadline)))
    if thread.is_alive():
        raise FetchError(f"抓取超过硬超时（{float(deadline):.0f}s），本次跳过")
    if "error" in result:
        raise result["error"]
    return result["value"]


def diff_entries(old: dict, new: dict) -> list[dict]:
    """价格差异列表，供候选确认页展示。"""
    changes: list[dict] = []
    old_prices = old.get("prices") or {}
    new_prices = new.get("prices") or {}
    for item in schema.PRICE_ITEMS:
        old_tiers = old_prices.get(item) or {}
        new_tiers = new_prices.get(item) or {}
        for tier in sorted(set(old_tiers) | set(new_tiers)):
            before, after = old_tiers.get(tier), new_tiers.get(tier)
            if before is None and after is None:
                continue
            if before is not None and after is not None and abs(float(before) - float(after)) < 1e-9:
                continue
            pct = None
            if before not in (None, 0):
                pct = round((float(after or 0) - float(before)) / float(before) * 100, 1)
            changes.append(
                {
                    "item": item,
                    "tier": tier,
                    "old": before,
                    "new": after,
                    "pct": pct,
                }
            )
    # 未来生效价（next_prices）也参与比对，否则调价计划变化会被忽略
    old_next = old.get("next_prices") or {}
    new_next = new.get("next_prices") or {}
    for item in schema.PRICE_ITEMS:
        old_tiers = old_next.get(item) or {}
        new_tiers = new_next.get(item) or {}
        for tier in sorted(set(old_tiers) | set(new_tiers)):
            before, after = old_tiers.get(tier), new_tiers.get(tier)
            if before is None and after is None:
                continue
            if before is not None and after is not None and abs(float(before) - float(after)) < 1e-9:
                continue
            pct = None
            if before not in (None, 0):
                pct = round((float(after or 0) - float(before)) / float(before) * 100, 1)
            changes.append(
                {"item": f"next:{item}", "tier": tier, "old": before, "new": after, "pct": pct}
            )
    if (old.get("next_prices") or new.get("next_prices")) and old.get("effective_at") != new.get("effective_at"):
        changes.append(
            {"item": "effective_at", "tier": "", "old": old.get("effective_at"), "new": new.get("effective_at"), "pct": None}
        )
    for key in ("currency", "unit_tokens"):
        if old.get(key) != new.get(key):
            changes.append({"item": key, "tier": "", "old": old.get(key), "new": new.get(key), "pct": None})
    return changes


def max_change_ratio(changes: list[dict]) -> float:
    ratios = [abs(change["pct"]) for change in changes if change.get("pct") is not None]
    return (max(ratios) / 100.0) if ratios else 0.0


def merge_entry(old: dict, new: dict) -> dict:
    """把来源解析的新记录合并进旧记录：官方没提供的字段沿用旧值。"""
    merged = dict(new)
    if not merged.get("peak_rule") and old.get("peak_rule"):
        merged["peak_rule"] = old["peak_rule"]
    if not merged.get("aliases") and old.get("aliases"):
        merged["aliases"] = list(old["aliases"])
    if not merged.get("next_prices") and old.get("next_prices"):
        merged["next_prices"] = old["next_prices"]
        merged["effective_at"] = old.get("effective_at")
    if not merged.get("display_name"):
        merged["display_name"] = old.get("display_name") or merged.get("model")
    merged["content_hash"] = schema.content_hash(merged)
    return merged


def _all_zero(entry: dict) -> bool:
    prices = entry.get("prices") or {}
    if not prices:
        return True
    for tiers in prices.values():
        if any(float(value) > 0 for value in tiers.values()):
            return False
    return True


# ------------------------------------------------------------------ 主流程


def run_sync(
    store: CatalogStore,
    sources: list[dict] | None = None,
    *,
    timeout: float = 15,
    retries: int = 2,
    auto_fill_new_models: bool = True,
    auto_apply_updates: bool = False,
    review_threshold: float = 0.1,
    manual: bool = False,
    only: list[str] | None = None,
    fetch: Callable[..., tuple[str | None, dict]] | None = None,
    hard_timeout: float | None = None,
) -> dict:
    """执行一轮同步；返回摘要，完整结果也写进 sync_status.json。"""
    sources = sources if sources is not None else load_sources()
    fetcher = fetch or fetch_text
    now = schema.now_iso()
    effective = store.effective()
    entries = [schema.normalize_entry(entry) for entry in effective.get("entries") or []]
    entries_by_key = {schema.entry_key(entry): entry for entry in entries}
    pending_candidates: list[dict] = []
    fetched_urls: list[str] = []
    results: list[dict] = []
    changed = False
    statuses = store.sync_status().get("sources") or {}

    for source in sources:
        provider = str(source.get("provider") or "").strip().lower()
        if not provider or not source.get("enabled"):
            continue
        if only and provider not in only:
            continue
        previous_status = statuses.get(provider) or {}
        if not manual and previous_status.get("paused"):
            results.append({"provider": provider, "ok": False, "skipped": True, "error": "连续解析失败，已暂停自动同步"})
            continue
        urls = [url for url in (source.get("pricing_urls") or []) if _clean_url(url)]
        if not urls:
            results.append({"provider": provider, "ok": False, "error": "没有配置定价页地址"})
            continue
        url = urls[0]
        started = time.time()
        try:
            adapter = get_adapter(str(source.get("adapter") or "generic_table"))
            text, info = fetch_with_deadline(
                fetcher,
                url,
                timeout=timeout,
                retries=retries,
                cache_dir=store.cache_dir,
                hard_timeout=hard_timeout,
            )
            if text is None:
                store.update_sync_status(
                    provider,
                    ok=True,
                    unchanged=True,
                    last_checked_at=now,
                    last_success_at=previous_status.get("last_success_at") or now,
                    error=None,
                    error_streak=0,
                    paused=False,
                )
                results.append({"provider": provider, "ok": True, "unchanged": True, "seconds": round(time.time() - started, 2)})
                continue
            parsed = adapter.parse(text, source)
            fetched_urls.append(url)
            fresh: list[dict] = []
            rejected: list[str] = []
            for item in parsed:
                try:
                    entry = build_entry(
                        item,
                        source,
                        fetched_at=now,
                        parser_version=str(source.get("parser_version") or "1"),
                        url=url,
                    )
                except Exception as exc:  # noqa: BLE001 - 单条坏数据不拖垮整批
                    rejected.append(f"{getattr(item, 'model', '?')}: {exc}")
                    continue
                entry["provider"] = provider
                errors = schema.validate_entry(entry)
                if errors:
                    rejected.append(f"{entry.get('model')}: {'; '.join(errors)}")
                    continue
                fresh.append(schema.normalize_entry(entry))
            if not fresh:
                raise AdapterError("解析结果全部未通过校验" + (f"：{rejected[:2]}" if rejected else ""))
            if all(_all_zero(entry) for entry in fresh):
                raise AdapterError("解析出的价格全部为 0，放弃本次结果")

            touched: set[str] = set()
            for new in fresh:
                key = schema.entry_key(new)
                touched.add(key)
                old = entries_by_key.get(key)
                if old is None:
                    if auto_fill_new_models:
                        entries.append(new)
                        entries_by_key[key] = new
                        changed = True
                    else:
                        pending_candidates.append(
                            {
                                "kind": "new_model",
                                "provider": provider,
                                "model": new["model"],
                                "new": new,
                                "old": None,
                                "changes": [],
                                "confidence": 0.9,
                                "source_url": new.get("source_url"),
                            }
                        )
                    continue
                merged = merge_entry(old, new)
                changes = diff_entries(old, merged)
                if not changes:
                    continue
                ratio = max_change_ratio(changes)
                big = ratio > review_threshold
                if auto_apply_updates and not big and not old.get("locked"):
                    for index, entry in enumerate(entries):
                        if schema.entry_key(entry) == key:
                            entries[index] = merged
                            break
                    entries_by_key[key] = merged
                    changed = True
                else:
                    pending_candidates.append(
                        {
                            "kind": "price_change",
                            "provider": provider,
                            "model": merged["model"],
                            "new": merged,
                            "old": old,
                            "changes": changes,
                            "confidence": 0.9,
                            "large_change": big,
                            "source_url": merged.get("source_url"),
                        }
                    )

            for key, entry in list(entries_by_key.items()):
                if entry.get("provider") != provider or key in touched:
                    continue
                if entry.get("status") == "possibly_offline":
                    continue
                updated = dict(entry)
                updated["status"] = "possibly_offline"
                updated["missing_since"] = now
                for index, item in enumerate(entries):
                    if schema.entry_key(item) == key:
                        entries[index] = updated
                        break
                entries_by_key[key] = updated
                changed = True

            store.update_sync_status(
                provider,
                ok=True,
                unchanged=False,
                last_checked_at=now,
                last_success_at=now,
                error=None,
                error_streak=0,
                paused=False,
                models=len(fresh),
                rejected=len(rejected),
                effective_url=url,
            )
            results.append(
                {
                    "provider": provider,
                    "ok": True,
                    "unchanged": False,
                    "models": len(fresh),
                    "rejected": len(rejected),
                    "seconds": round(time.time() - started, 2),
                }
            )
        except Exception as exc:  # noqa: BLE001 - 单个来源失败不影响其它来源
            streak = int(previous_status.get("error_streak") or 0) + 1
            store.update_sync_status(
                provider,
                ok=False,
                last_checked_at=now,
                last_error=f"{type(exc).__name__}: {str(exc)[:300]}",
                error_streak=streak,
                paused=streak >= MAX_ERROR_STREAK,
            )
            results.append(
                {
                    "provider": provider,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    "seconds": round(time.time() - started, 2),
                }
            )

    added = store.add_candidates(pending_candidates) if pending_candidates else []
    version = None
    if changed:
        ok_count = sum(1 for item in results if item.get("ok"))
        meta = store.publish(
            entries,
            reason="sync",
            extra_meta={
                "sources_succeeded": ok_count,
                "sources_failed": sum(1 for item in results if not item.get("ok")),
                "candidates": len(pending_candidates),
            },
        )
        version = meta.get("catalog_version")

    # 只有把这一轮的候选/目录都落盘之后，抓取缓存才算「已应用」；否则下次抓取还要
    # 重新解析这个来源，避免「上一轮卡在别处没发布、下一轮却被缓存当成未变化」。
    for url in fetched_urls:
        mark_cache_applied(url, store.cache_dir)

    summary = {
        "at": now,
        "manual": manual,
        "sources": results,
        "sources_ok": sum(1 for item in results if item.get("ok")),
        "sources_failed": sum(1 for item in results if not item.get("ok")),
        "candidates": len(pending_candidates),
        "candidates_added": len(added),
        "published_version": version,
    }
    store.set_sync_run(summary)
    return summary


def sync_pending_models(store: CatalogStore, observed: list[dict], index) -> int:
    """把观测到、但目录里匹配不到的模型登记进补价队列；已经能匹配的条目清掉。

    ``observed`` 每项至少带 ``model_raw`` 与 ``provider_hint``，可带 ``vendor``
    （已确认的官方厂商）与 ``base_url_host``。这里只做登记，不联网。
    """
    items = store.pending_models()
    if index is not None and items:
        kept = []
        for item in items:
            match = index.match(str(item.get("model_raw") or ""), item.get("vendor") or None)
            if match.ok:
                continue
            kept.append(item)
        if len(kept) != len(items):
            store.save_pending_models(kept)
    known = {
        (normalize_model(item.get("model_raw")), str(item.get("provider_hint") or "").lower())
        for item in store.pending_models()
    }
    newly: list[dict] = []
    for item in observed:
        model_raw = str(item.get("model_raw") or "").strip()
        if not model_raw:
            continue
        signature = (normalize_model(model_raw), str(item.get("provider_hint") or "").lower())
        if signature in known:
            continue
        known.add(signature)
        newly.append(item)
    return store.upsert_pending(newly)
