"""模型账本聚合层：模型对比、费用趋势、单模型下钻、总览与覆盖率。

数据仍来自 AstrBot 的 ``data_v4.db``（``chat_request_stats`` + 历史
``provider_stats``），与 ``ctx_stats`` 的旧统计互不影响。每个请求的费用都按
「模型 + 渠道」解析出来的价格现算：没有价格的请求只计数、不进总费用。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

try:  # 插件以包的方式加载
    from . import ctx_core
    from .price_book import (
        REG_AMBIGUOUS,
        REG_DEFAULT,
        REG_MANUAL,
        REG_MATCHED_ALIAS,
        REG_MATCHED_OFFICIAL,
        REG_NEEDS_REVIEW,
        REG_NO_PUBLIC_PRICE,
        REG_SYNC_STALE,
        REG_THIRD_PARTY,
        REG_UNIDENTIFIED,
        STATUS_DEFAULT,
        STATUS_MANUAL,
        STATUS_OFFICIAL,
        STATUS_UNIDENTIFIED,
        STATUS_UNPRICED,
        PriceBook,
        ResolvedPrice,
    )
except ImportError:  # pragma: no cover - 兜底
    import ctx_core  # type: ignore[no-redef]
    from price_book import (  # type: ignore[no-redef]
        REG_AMBIGUOUS,
        REG_DEFAULT,
        REG_MANUAL,
        REG_MATCHED_ALIAS,
        REG_MATCHED_OFFICIAL,
        REG_NEEDS_REVIEW,
        REG_NO_PUBLIC_PRICE,
        REG_SYNC_STALE,
        REG_THIRD_PARTY,
        REG_UNIDENTIFIED,
        STATUS_DEFAULT,
        STATUS_MANUAL,
        STATUS_OFFICIAL,
        STATUS_UNIDENTIFIED,
        STATUS_UNPRICED,
        PriceBook,
        ResolvedPrice,
    )

# 已明确识别厂商和计费模型的匹配状态
_IDENTIFIED = {
    REG_MATCHED_OFFICIAL,
    REG_MATCHED_ALIAS,
    REG_SYNC_STALE,
    REG_THIRD_PARTY,
    REG_NEEDS_REVIEW,
    REG_MANUAL,
}
# 模型在官方目录里有对应价格（不管渠道是否允许自动套用）
_OFFICIAL_MATCHED = {
    REG_MATCHED_OFFICIAL,
    REG_MATCHED_ALIAS,
    REG_SYNC_STALE,
    REG_THIRD_PARTY,
    REG_NEEDS_REVIEW,
}
_CACHE_HIT_DOWN = {"input_hit"}


@dataclass
class LedgerRequest:
    at: datetime | None
    provider_id: str
    model: str
    miss: int
    hit: int
    out: int
    status: str
    seconds: float
    plugin_id: str = ""
    cid: str = ""
    umo: str = ""

    @property
    def ctx(self) -> int:
        return self.miss + self.hit

    @property
    def ok(self) -> bool:
        return (self.status or "").strip().lower() in {"completed", "success", "ok", ""}


# ---------------------------------------------------------------- 读库


def load_requests(con: sqlite3.Connection) -> list[LedgerRequest]:
    """用一条 UNION 读出新请求表与历史表。"""
    store_local = ctx_core._store_is_local(con)
    parts = []
    if ctx_core._has_ledger(con):
        parts.append(
            "SELECT created_at, provider_id, provider_model, token_input_other,"
            "       token_input_cached, token_output, status, duration,"
            "       COALESCE(plugin_id, '') AS plugin_id, conversation_id, umo"
            "  FROM chat_request_stats"
        )
    if ctx_core._has_provider_stats(con):
        parts.append(
            "SELECT created_at, provider_id, provider_model, token_input_other,"
            "       token_input_cached, token_output, status, end_time - start_time,"
            "       '' AS plugin_id, conversation_id, umo"
            "  FROM provider_stats WHERE agent_type = 'internal'"
        )
    if not parts:
        return []
    sql = " UNION ALL ".join(parts)
    sql = f"SELECT * FROM ({sql}) ORDER BY created_at"
    rows = con.execute(sql).fetchall()
    result: list[LedgerRequest] = []
    for row in rows:
        at = ctx_core._local(ctx_core._parse_dt(row[0]), store_local)
        try:
            seconds = float(row[7])
        except (TypeError, ValueError):
            seconds = 0.0
        result.append(
            LedgerRequest(
                at=at,
                provider_id=str(row[1] or ""),
                model=str(row[2] or ""),
                miss=int(row[3] or 0),
                hit=int(row[4] or 0),
                out=int(row[5] or 0),
                status=str(row[6] or ""),
                seconds=seconds if 0 < seconds < 3600 else 0.0,
                plugin_id=str(row[8] or ""),
                cid=str(row[9] or ""),
                umo=str(row[10] or ""),
            )
        )
    return result


# ---------------------------------------------------------------- 工具


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * ratio
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def default_range(now: datetime, days: int = 7) -> tuple[date, date]:
    today = now.date()
    return today - timedelta(days=max(1, int(days)) - 1), today


def _blank_group() -> dict:
    return {
        "requests": 0,
        "fail": 0,
        "miss": 0,
        "hit": 0,
        "out": 0,
        "costs": {},
        "latencies": [],
        "last_at": None,
    }


def _add(group: dict, req: LedgerRequest, rp: ResolvedPrice, cost: float | None) -> None:
    group["requests"] += 1
    if not req.ok:
        group["fail"] += 1
    group["miss"] += req.miss
    group["hit"] += req.hit
    group["out"] += req.out
    if req.seconds > 0:
        group["latencies"].append(req.seconds)
    if req.at is not None and (group["last_at"] is None or req.at > group["last_at"]):
        group["last_at"] = req.at
    if cost is not None and rp.currency:
        group["costs"][rp.currency] = group["costs"].get(rp.currency, 0.0) + float(cost)


def _round_money(value: float) -> float:
    return round(float(value), 6)


def _costs_json(costs: dict[str, float]) -> dict[str, float]:
    return {currency: _round_money(amount) for currency, amount in sorted(costs.items())}


class Ledger:
    """带计价器的请求聚合视图。"""

    def __init__(
        self,
        db_path: str,
        book: PriceBook,
        *,
        basis: str = "official",
        now: datetime | None = None,
        requests: list[LedgerRequest] | None = None,
    ):
        self.db_path = str(db_path)
        self.book = book
        self.basis = "list" if basis == "list" else "official"
        self.now = now or datetime.now()
        self._requests = requests

    # ------------------------------------------------------------ 取数
    def requests(self) -> list[LedgerRequest]:
        if self._requests is None:
            con = ctx_core.connect(self.db_path)
            try:
                self._requests = load_requests(con)
            finally:
                con.close()
        return self._requests

    def filtered(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        provider_id: str | None = None,
        model: str | None = None,
    ) -> list[LedgerRequest]:
        result: list[LedgerRequest] = []
        for req in self.requests():
            if start is not None or end is not None:
                if req.at is None:
                    continue
                day = req.at.date()
                if start is not None and day < start:
                    continue
                if end is not None and day > end:
                    continue
            if provider_id is not None and req.provider_id != provider_id:
                continue
            if model is not None and req.model != model:
                continue
            result.append(req)
        return result

    def quote(self, req: LedgerRequest) -> tuple[ResolvedPrice, float | None]:
        rp = self.book.resolve(req.model, req.provider_id)
        cost = self.book.cost(rp, req.miss, req.hit, req.out, req.at, self.basis)
        return rp, cost

    # ------------------------------------------------------------ 对比
    def compare(self, start: date | None = None, end: date | None = None) -> dict:
        groups: dict[tuple[str, str], dict] = {}
        prices: dict[tuple[str, str], ResolvedPrice] = {}
        for req in self.filtered(start, end):
            key = (req.provider_id, req.model)
            rp, cost = self.quote(req)
            prices[key] = rp
            group = groups.get(key)
            if group is None:
                group = groups[key] = _blank_group()
            _add(group, req, rp, cost)

        rows: list[dict] = []
        for key, group in groups.items():
            rp = prices[key]
            latencies = group["latencies"]
            ctx_tokens = group["miss"] + group["hit"]
            costs = _costs_json(group["costs"])
            rows.append(
                {
                    "key": f"{key[0]}|{key[1]}" if key[0] else key[1],
                    "provider_id": key[0],
                    "model": key[1],
                    "vendor": rp.vendor,
                    "billing_model": rp.billing_model,
                    "match": rp.match,
                    "price_status": rp.status,
                    "registry": rp.registry,
                    "locked": rp.locked,
                    "stale": rp.stale,
                    "source": rp.source,
                    "source_url": rp.source_url,
                    "fetched_at": rp.fetched_at,
                    "parser_version": rp.parser_version,
                    "currency": rp.currency,
                    "price_note": rp.note,
                    "reference": rp.reference,
                    "requests": group["requests"],
                    "fail": group["fail"],
                    "ok": group["requests"] - group["fail"],
                    "miss": group["miss"],
                    "hit": group["hit"],
                    "out": group["out"],
                    "ctx": ctx_tokens,
                    "cache_rate": round(group["hit"] / ctx_tokens * 100, 1) if ctx_tokens else 0.0,
                    "costs": costs,
                    "avg_seconds": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                    "p50_seconds": round(percentile(latencies, 0.5), 2),
                    "p95_seconds": round(percentile(latencies, 0.95), 2),
                    "last_at": group["last_at"].strftime("%Y-%m-%d %H:%M:%S") if group["last_at"] else None,
                }
            )

        totals_by_currency: dict[str, float] = {}
        for row in rows:
            for currency, amount in row["costs"].items():
                totals_by_currency[currency] = totals_by_currency.get(currency, 0.0) + amount
        for row in rows:
            if row["costs"]:
                primary_currency = max(row["costs"], key=lambda cur: row["costs"][cur])
                amount = row["costs"][primary_currency]
                total = totals_by_currency.get(primary_currency) or 0.0
                row["primary_currency"] = primary_currency
                row["primary_cost"] = _round_money(amount)
                row["share"] = round(amount / total * 100, 1) if total else 0.0
                row["avg_cost"] = _round_money(amount / row["ok"]) if row["ok"] else None
            else:
                row["primary_currency"] = ""
                row["primary_cost"] = None
                row["share"] = 0.0
                row["avg_cost"] = None

        rows.sort(key=lambda r: (-r["requests"], r["model"]))
        return {
            "range": {"start": start.isoformat() if start else None, "end": end.isoformat() if end else None},
            "basis": self.basis,
            "rows": rows,
            "totals_by_currency": _costs_json(totals_by_currency),
            "display": self.book.convert(totals_by_currency),
        }

    # ------------------------------------------------------------ 趋势
    def trend(self, start: date, end: date) -> dict:
        days: list[date] = []
        cursor = start
        while cursor <= end and len(days) < 92:
            days.append(cursor)
            cursor += timedelta(days=1)
        buckets: dict[date, dict] = {
            day: {"requests": 0, "currencies": {}} for day in days
        }
        models: dict[str, dict] = {}
        for req in self.filtered(start, end):
            if req.at is None or req.at.date() not in buckets:
                continue
            rp, cost = self.quote(req)
            bucket = buckets[req.at.date()]
            bucket["requests"] += 1
            key = f"{req.provider_id}|{req.model}" if req.provider_id else req.model
            models.setdefault(
                key,
                {
                    "key": key,
                    "provider_id": req.provider_id,
                    "model": req.model,
                    "currency": rp.currency if cost is not None else "",
                },
            )
            if cost is None or not rp.currency:
                continue
            currency_bucket = bucket["currencies"].setdefault(
                rp.currency, {"total": 0.0, "models": {}}
            )
            currency_bucket["total"] += float(cost)
            currency_bucket["models"][key] = currency_bucket["models"].get(key, 0.0) + float(cost)

        payload_days = []
        for day in days:
            bucket = buckets[day]
            currencies = {}
            for currency, entry in bucket["currencies"].items():
                currencies[currency] = {
                    "total": _round_money(entry["total"]),
                    "models": {key: _round_money(value) for key, value in entry["models"].items()},
                }
            payload_days.append(
                {
                    "date": day.isoformat(),
                    "requests": bucket["requests"],
                    "currencies": currencies,
                }
            )
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": payload_days,
            "models": list(models.values()),
            "basis": self.basis,
        }

    # ------------------------------------------------------------ 总览
    def _cost_totals(
        self, requests: list[LedgerRequest]
    ) -> tuple[dict[str, float], int, int, int, int]:
        costs: dict[str, float] = {}
        priced = unpriced = unidentified = 0
        for req in requests:
            rp, cost = self.quote(req)
            if rp.status == STATUS_UNIDENTIFIED:
                unidentified += 1
            if cost is None:
                unpriced += 1
                continue
            priced += 1
            if rp.currency:
                costs[rp.currency] = costs.get(rp.currency, 0.0) + float(cost)
        return costs, priced, unpriced, unidentified, 0

    def _coverage(self, requests: list[LedgerRequest]) -> dict:
        total = len(requests)
        identified = auto = official_matched = 0
        unpriced = unidentified = third_party = 0
        for req in requests:
            rp, cost = self.quote(req)
            if rp.registry in _IDENTIFIED:
                identified += 1
            if rp.registry in _OFFICIAL_MATCHED:
                official_matched += 1
            if rp.status == STATUS_OFFICIAL:
                auto += 1
            if rp.status == STATUS_UNPRICED:
                unpriced += 1
            if rp.status == STATUS_UNIDENTIFIED:
                unidentified += 1
            if rp.registry == REG_THIRD_PARTY:
                third_party += 1
        return {
            "requests": total,
            "identified": identified,
            "identification_coverage": round(identified / total * 100, 1) if total else 0.0,
            "official_matched": official_matched,
            "auto_priced": auto,
            "auto_pricing_coverage": round(auto / official_matched * 100, 1) if official_matched else 0.0,
            "third_party_reference": third_party,
            "unpriced": unpriced,
            "unidentified": unidentified,
        }

    def overview(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        catalog: dict | None = None,
    ) -> dict:
        requests = self.requests()
        scoped = self.filtered(start, end)
        totals = self._coverage(scoped)
        costs, priced, unpriced, unidentified, _ = self._cost_totals(scoped)

        all_dates = [req.at.date() for req in requests if req.at is not None]
        today = self.now.date()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        periods: dict[str, dict] = {}
        for name, period_start, period_end in (
            ("today", today, today),
            ("week", week_start, today),
            ("month", month_start, today),
            ("all", None, None),
        ):
            subset = self.filtered(period_start, period_end)
            period_costs, period_priced, period_unpriced, period_unidentified, _ = self._cost_totals(subset)
            periods[name] = {
                "requests": len(subset),
                "priced_requests": period_priced,
                "unpriced_requests": period_unpriced,
                "unidentified_requests": period_unidentified,
                "costs": _costs_json(period_costs),
                "display": self.book.convert(period_costs),
            }

        models_seen = {(req.provider_id, req.model) for req in requests}
        scoped_models = {(req.provider_id, req.model) for req in scoped}
        priced_models = 0
        unpriced_models = 0
        for provider_id, model in scoped_models:
            rp = self.book.resolve(model, provider_id)
            if rp.priced:
                priced_models += 1
            else:
                unpriced_models += 1

        latencies = [req.seconds for req in scoped if req.seconds > 0]
        response: dict[str, Any] = {
            "now": self.now.strftime("%Y-%m-%d %H:%M:%S"),
            "range": {
                "start": start.isoformat() if start else (min(all_dates).isoformat() if all_dates else None),
                "end": end.isoformat() if end else today.isoformat(),
            },
            "basis": self.basis,
            "totals": {
                **totals,
                "costs": _costs_json(costs),
                "display": self.book.convert(costs),
                "priced_requests": priced,
                "unpriced_requests": unpriced,
                "unidentified_requests": unidentified,
                "models": len(scoped_models),
                "models_seen": len(models_seen),
                "priced_models": priced_models,
                "unpriced_models": unpriced_models,
                "requests": len(scoped),
                "miss": sum(req.miss for req in scoped),
                "hit": sum(req.hit for req in scoped),
                "out": sum(req.out for req in scoped),
                "fail": sum(1 for req in scoped if not req.ok),
                "cache_rate": (
                    round(sum(req.hit for req in scoped) / max(1, sum(req.ctx for req in scoped)) * 100, 1)
                ),
                "latency": {
                    "avg": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                    "p50": round(percentile(latencies, 0.5), 2),
                    "p95": round(percentile(latencies, 0.95), 2),
                },
            },
            "periods": periods,
            "catalog": catalog or {},
        }
        return response

    # ------------------------------------------------------------ 下钻
    def detail(
        self,
        provider_id: str,
        model: str,
        start: date | None = None,
        end: date | None = None,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        matched = self.filtered(
            start, end, provider_id=provider_id if provider_id else None, model=model
        )
        matched.sort(key=lambda req: req.at or datetime.min, reverse=True)
        total = len(matched)
        page = matched[offset : offset + max(1, min(int(limit), 500))]
        rows: list[dict] = []
        costs: dict[str, float] = {}
        for req in page:
            rp, cost = self.quote(req)
            if cost is not None and rp.currency:
                costs[rp.currency] = costs.get(rp.currency, 0.0) + float(cost)
            rows.append(
                {
                    "at": req.at.strftime("%Y-%m-%d %H:%M:%S") if req.at else None,
                    "at_ts": int(req.at.timestamp()) if req.at else None,
                    "model": req.model,
                    "provider_id": req.provider_id,
                    "vendor": rp.vendor,
                    "billing_model": rp.billing_model,
                    "match": rp.match,
                    "price_status": rp.status,
                    "registry": rp.registry,
                    "currency": rp.currency,
                    "cost": _round_money(cost) if cost is not None else None,
                    "tier": self.book.band(rp, req.at, self.basis) if cost is not None else "",
                    "factor": round(self.book.factor(rp, req.at, self.basis), 4) if cost is not None else None,
                    "miss": req.miss,
                    "hit": req.hit,
                    "out": req.out,
                    "ctx": req.ctx,
                    "rate": round(req.hit / req.ctx * 100, 1) if req.ctx else 0.0,
                    "status": req.status or "completed",
                    "ok": req.ok,
                    "seconds": req.seconds,
                    "plugin_id": req.plugin_id,
                    "cid": req.cid,
                    "umo": req.umo,
                    "source": rp.source,
                    "source_url": rp.source_url,
                    "fetched_at": rp.fetched_at,
                    "parser_version": rp.parser_version,
                    "locked": rp.locked,
                    "stale": rp.stale,
                    "note": rp.note,
                    "reference": rp.reference,
                }
            )
        return {
            "provider_id": provider_id,
            "model": model,
            "total": total,
            "offset": offset,
            "limit": limit,
            "rows": rows,
            "costs": _costs_json(costs),
            "display": self.book.convert(costs),
        }

    # ------------------------------------------------------------ 注册表
    def registry(self, start: date | None = None, end: date | None = None) -> dict:
        """已出现的模型 + 渠道 + 匹配/价格状态（用于「模型识别」与价格中心）。"""
        groups: dict[tuple[str, str], dict] = {}
        prices: dict[tuple[str, str], ResolvedPrice] = {}
        for req in self.filtered(start, end):
            key = (req.provider_id, req.model)
            rp, cost = self.quote(req)
            prices[key] = rp
            group = groups.setdefault(
                key,
                {"requests": 0, "miss": 0, "hit": 0, "out": 0, "costs": {}, "last_at": None},
            )
            group["requests"] += 1
            group["miss"] += req.miss
            group["hit"] += req.hit
            group["out"] += req.out
            if cost is not None and rp.currency:
                group["costs"][rp.currency] = group["costs"].get(rp.currency, 0.0) + float(cost)
            if req.at is not None and (group["last_at"] is None or req.at > group["last_at"]):
                group["last_at"] = req.at

        rows: list[dict] = []
        for key, group in groups.items():
            rp = prices[key]
            channel = None
            if self.book.resolver is not None:
                info = self.book.resolver.resolve(rp.provider_id)
                channel = {
                    "source_id": info.source_id,
                    "host": info.host,
                    "known": info.known,
                    "official": info.official,
                    "vendor": info.vendor,
                    "note": info.note,
                }
            rows.append(
                {
                    "provider_id": key[0],
                    "model": key[1],
                    "vendor": rp.vendor,
                    "billing_model": rp.billing_model,
                    "match": rp.match,
                    "price_status": rp.status,
                    "registry": rp.registry,
                    "locked": rp.locked,
                    "stale": rp.stale,
                    "source": rp.source,
                    "source_url": rp.source_url,
                    "fetched_at": rp.fetched_at,
                    "currency": rp.currency,
                    "note": rp.note,
                    "reference": rp.reference,
                    "channel": channel,
                    "requests": group["requests"],
                    "miss": group["miss"],
                    "hit": group["hit"],
                    "out": group["out"],
                    "costs": _costs_json(group["costs"]),
                    "last_at": group["last_at"].strftime("%Y-%m-%d %H:%M:%S") if group["last_at"] else None,
                }
            )
        rows.sort(key=lambda row: -row["requests"])
        return {"rows": rows, "total": len(rows)}

    def unmatched_observed(self) -> list[dict]:
        """观测到但没有可自动套用价格的模型，用于补价队列。"""
        result: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for req in self.requests():
            key = (req.provider_id, req.model)
            if key in seen:
                continue
            seen.add(key)
            rp = self.book.resolve(req.model, req.provider_id)
            if rp.registry in (REG_MATCHED_OFFICIAL, REG_MATCHED_ALIAS, REG_SYNC_STALE, REG_MANUAL):
                continue
            channel = (
                self.book.resolver.resolve(req.provider_id)
                if self.book.resolver is not None
                else None
            )
            result.append(
                {
                    "model_raw": req.model,
                    "provider_hint": req.provider_id,
                    "vendor": channel.vendor if channel else None,
                    "base_url_host": channel.host if channel else "",
                }
            )
        return result


def csv_escape(value: Any) -> str:
    text = "" if value is None else str(value)
    if any(char in text for char in (",", '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


def compare_csv(compare_payload: dict) -> str:
    """模型汇总 CSV（带 BOM，Excel 直接打开不乱码）。"""
    header = [
        "provider_id",
        "model",
        "vendor",
        "billing_model",
        "price_status",
        "registry",
        "requests",
        "ok",
        "fail",
        "input_miss",
        "input_hit",
        "output",
        "cache_rate",
        "costs",
        "currency",
        "avg_cost",
        "share",
        "avg_seconds",
        "p50_seconds",
        "p95_seconds",
        "last_at",
        "source_url",
    ]
    lines = [",".join(header)]
    for row in compare_payload.get("rows") or []:
        lines.append(
            ",".join(
                csv_escape(value)
                for value in (
                    row.get("provider_id"),
                    row.get("model"),
                    row.get("vendor"),
                    row.get("billing_model"),
                    row.get("price_status"),
                    row.get("registry"),
                    row.get("requests"),
                    row.get("ok"),
                    row.get("fail"),
                    row.get("miss"),
                    row.get("hit"),
                    row.get("out"),
                    row.get("cache_rate"),
                    "; ".join(f"{cur}={amount}" for cur, amount in (row.get("costs") or {}).items()),
                    row.get("primary_currency"),
                    row.get("avg_cost"),
                    row.get("share"),
                    row.get("avg_seconds"),
                    row.get("p50_seconds"),
                    row.get("p95_seconds"),
                    row.get("last_at"),
                    row.get("source_url"),
                )
            )
        )
    return "\ufeff" + "\n".join(lines) + "\n"


def detail_csv(detail_payload: dict) -> str:
    header = [
        "at",
        "provider_id",
        "model",
        "billing_model",
        "price_status",
        "currency",
        "cost",
        "tier",
        "input_miss",
        "input_hit",
        "output",
        "status",
        "seconds",
        "plugin_id",
        "conversation_id",
        "umo",
        "source_url",
    ]
    lines = [",".join(header)]
    for row in detail_payload.get("rows") or []:
        lines.append(
            ",".join(
                csv_escape(value)
                for value in (
                    row.get("at"),
                    row.get("provider_id"),
                    row.get("model"),
                    row.get("billing_model"),
                    row.get("price_status"),
                    row.get("currency"),
                    row.get("cost"),
                    row.get("tier"),
                    row.get("miss"),
                    row.get("hit"),
                    row.get("out"),
                    row.get("status"),
                    row.get("seconds"),
                    row.get("plugin_id"),
                    row.get("cid"),
                    row.get("umo"),
                    row.get("source_url"),
                )
            )
        )
    return "\ufeff" + "\n".join(lines) + "\n"


__all__ = [
    "Ledger",
    "LedgerRequest",
    "load_requests",
    "percentile",
    "parse_date",
    "default_range",
    "compare_csv",
    "detail_csv",
]

# 未直接使用但保留的常量（供调用方引用）
_ = (REG_AMBIGUOUS, REG_DEFAULT, REG_NO_PUBLIC_PRICE, REG_UNIDENTIFIED,
     STATUS_DEFAULT, STATUS_MANUAL, STATUS_UNPRICED, _CACHE_HIT_DOWN)
