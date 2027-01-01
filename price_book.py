"""分模型计价：手工价 > 官方目录 > 显式默认价 > 待计价。

``PriceBook.resolve()`` 回答「这个模型这次请求按什么价格算」：

==================  ==========================================  ====================
价格状态              含义                                         费用
==================  ==========================================  ====================
``manual``          手工价（配置的 model_prices / 价格中心 / 导入）  按手工价
``official``        官方目录（内置或同步确认）                     按官方价
``default``         显式开启后才出现的默认价估算                    按默认价
``unpriced``        没有可用价格                                    不计入总费用
``unidentified``    请求没记录模型名                                不计入总费用
==================  ==========================================  ====================

是否「能自动套官方价」由渠道决定：官方 Base URL 才自动套；第三方中转只给参考价
（``registry=third_party_reference``），渠道无法确认时进待确认
（``registry=needs_review``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

try:  # 插件以包的方式加载
    from .model_registry import Channel, ChannelResolver
    from .pricing import schema
    from .pricing.matcher import CatalogIndex, normalize_model
except ImportError:  # pragma: no cover - 命令行/兜底
    from model_registry import Channel, ChannelResolver  # type: ignore[no-redef]
    from pricing import schema  # type: ignore[no-redef]
    from pricing.matcher import CatalogIndex, normalize_model  # type: ignore[no-redef]

# ---------------------------------------------------------------- 状态

STATUS_MANUAL = "manual"
STATUS_OFFICIAL = "official"
STATUS_DEFAULT = "default"
STATUS_UNPRICED = "unpriced"
STATUS_UNIDENTIFIED = "unidentified"

REG_MATCHED_OFFICIAL = "matched_official"
REG_MATCHED_ALIAS = "matched_alias"
REG_NEEDS_REVIEW = "needs_review"
REG_THIRD_PARTY = "third_party_reference"
REG_NO_PUBLIC_PRICE = "no_public_price"
REG_AMBIGUOUS = "ambiguous_model"
REG_SYNC_STALE = "sync_stale"
REG_MANUAL = "manual"
REG_DEFAULT = "default"
REG_UNIDENTIFIED = "unidentified"

_LOCAL_TZ = datetime.now().astimezone().tzinfo
_FALLBACK_TZ = {
    "utc": timezone.utc,
    "etc/utc": timezone.utc,
    "gmt": timezone.utc,
    "asia/shanghai": timezone(timedelta(hours=8)),
    "asia/beijing": timezone(timedelta(hours=8)),
    "asia/tokyo": timezone(timedelta(hours=9)),
    "america/los_angeles": timezone(timedelta(hours=-8)),
    "america/new_york": timezone(timedelta(hours=-5)),
    "europe/london": timezone.utc,
}


@dataclass
class ResolvedPrice:
    """一次（模型，渠道）解析出来的计价结果。价格都是「每 token」，随币种。"""

    status: str
    registry: str
    provider_id: str
    model_raw: str
    vendor: str | None
    billing_model: str
    match: str
    currency: str
    prices: dict[str, dict[str, float]] | None
    peak_rule: dict | None
    next_prices: dict[str, dict[str, float]] | None
    effective_at: datetime | None
    source: str
    source_url: str
    fetched_at: str
    parser_version: str
    locked: bool
    stale: bool
    note: str
    reference: dict | None = None
    extra: dict = field(default_factory=dict)

    @property
    def priced(self) -> bool:
        return bool(self.prices)

    @property
    def label(self) -> str:
        return self.status


def pick_tier(tiers: dict[str, float], band: str) -> float | None:
    """在某个计费项的分时价里取 band 档；缺档时按标准价/峰价兜底。"""
    if not tiers:
        return None
    if band in tiers:
        return tiers[band]
    if "standard" in tiers:
        return tiers["standard"]
    if band == "offpeak" and "peak" in tiers:
        return tiers["peak"]
    if band == "peak" and "offpeak" in tiers:
        return tiers["offpeak"]
    return next(iter(tiers.values()), None)


def _rule_tz(tz_name: str | None):
    name = str(tz_name or "UTC")
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - 没有 tzdata 时退回固定偏移
        return _FALLBACK_TZ.get(name.lower(), timezone.utc)


def _rule_local(at: datetime, tz_name: str | None) -> datetime:
    """把本地 naive 时间换到规则时区。"""
    aware = at.replace(tzinfo=_LOCAL_TZ) if at.tzinfo is None else at
    return aware.astimezone(_rule_tz(tz_name))


def is_peak(
    rule: dict | None,
    at: datetime | None,
    holidays: tuple[str, ...] | list[str] = (),
) -> bool:
    """按规则判断请求时刻是否峰时；时间未知时按峰时（不趁机打折）。

    只认规则自带的 ``workdays``：调休补班不改变官方规则的星期判断
    （DeepSeek 官方口径是周一至周五，周末补班也照样算谷时）。
    """
    if not rule or not rule.get("windows"):
        return False
    if at is None:
        return True
    try:
        local = _rule_local(at, rule.get("timezone"))
    except Exception:  # noqa: BLE001
        local = at
    day = local.date()
    day_text = day.isoformat()
    rule_workdays = {str(day) for day in rule.get("workdays") or []}
    if day_text in rule_workdays:
        is_workday = True
    else:
        rule_holidays = {str(day) for day in rule.get("holidays") or []}
        if rule.get("exclude_cn_public_holidays"):
            rule_holidays |= set(holidays or ())
        if day_text in rule_holidays:
            is_workday = False
        else:
            weekdays = rule.get("weekdays") or [1, 2, 3, 4, 5]
            is_workday = day.isoweekday() in set(int(d) for d in weekdays)
    if not is_workday:
        return False
    minute = local.hour * 60 + local.minute
    for window in rule.get("windows") or []:
        try:
            start = _minutes(str(window[0]))
            end = _minutes(str(window[1]))
        except (IndexError, TypeError, ValueError):
            continue
        if start is not None and end is not None and start <= minute < end:
            return True
    return False


def _minutes(text: str) -> int | None:
    parts = str(text).split(":")
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]) * 60 + int(parts[1])
    except ValueError:
        return None


def _per_token(prices: dict, unit_tokens: float) -> dict[str, dict[str, float]]:
    unit = float(unit_tokens or schema.DEFAULT_UNIT_TOKENS)
    if unit <= 0:
        unit = schema.DEFAULT_UNIT_TOKENS
    return {
        item: {tier: float(value) / unit for tier, value in tiers.items()}
        for item, tiers in prices.items()
    }


class PriceBook:
    """当前有效目录 + 手工价 + 默认价的计价器。"""

    def __init__(
        self,
        entries: list[dict],
        *,
        index: CatalogIndex | None = None,
        manual_items: list[dict] | None = None,
        default_prices: dict | None = None,
        allow_default: bool = False,
        legacy_factor: Callable[[datetime | None], float] | None = None,
        holidays: tuple[str, ...] | list[str] = (),
        display_currency: str = "CNY",
        usd_cny_rate: float | None = None,
        require_official_channel: bool = True,
        sync_statuses: dict | None = None,
        resolver: ChannelResolver | None = None,
    ):
        self.entries = list(entries or [])
        self.index = index or CatalogIndex(self.entries)
        self.resolver = resolver
        self.manual_items = list(manual_items or [])
        self.default_prices = _per_token(schema.normalize_prices(default_prices), schema.DEFAULT_UNIT_TOKENS) if default_prices else None
        self.allow_default = bool(allow_default)
        self.legacy_factor = legacy_factor
        self.holidays = tuple(str(day) for day in (holidays or ()) if str(day).strip())
        self.display_currency = str(display_currency or "CNY").upper()
        self.usd_cny_rate = float(usd_cny_rate) if usd_cny_rate else None
        self.require_official_channel = bool(require_official_channel)
        self.sync_statuses = dict(sync_statuses or {})
        self._cache: dict[tuple[str, str], ResolvedPrice] = {}
        self._manual: dict[str, dict] = {}
        for item in self.manual_items:
            key = str(item.get("id") or "").strip().lower()
            if key:
                self._manual[key] = item

    # -------------------------------------------------------------- 手工价
    def _manual_lookup(self, provider_id: str, vendor: str | None, model_norm: str) -> dict | None:
        keys = []
        if provider_id:
            keys.append(f"{str(provider_id).strip().lower()}|{model_norm}")
        if vendor:
            keys.append(f"{str(vendor).strip().lower()}|{model_norm}")
        keys.append(model_norm)
        leaf = model_norm.rsplit("/", 1)[-1]
        if leaf != model_norm:
            if provider_id:
                keys.append(f"{str(provider_id).strip().lower()}|{leaf}")
            if vendor:
                keys.append(f"{str(vendor).strip().lower()}|{leaf}")
            keys.append(leaf)
        for key in keys:
            item = self._manual.get(key)
            if item is not None:
                return item
        return None

    # -------------------------------------------------------------- 解析
    def resolve(self, model_raw: str, provider_id: str = "") -> ResolvedPrice:
        """解析一个请求模型名的价格；结果按 (模型, 渠道) 缓存。"""
        cache_key = (str(model_raw or ""), str(provider_id or ""))
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        resolved = self._resolve(model_raw, provider_id)
        self._cache[cache_key] = resolved
        return resolved

    def _resolve(self, model_raw: str, provider_id: str) -> ResolvedPrice:
        raw = str(model_raw or "").strip()
        provider_id = str(provider_id or "").strip()
        model_norm = normalize_model(raw)
        channel: Channel
        if self.resolver is not None:
            channel = self.resolver.resolve(provider_id)
        else:
            channel = Channel(
                provider_id,
                "",
                "",
                None,
                False,
                False,
                "未提供渠道解析器，无法确认是否为官方渠道",
            )

        if not model_norm:
            return ResolvedPrice(
                status=STATUS_UNIDENTIFIED,
                registry=REG_UNIDENTIFIED,
                provider_id=provider_id,
                model_raw=raw,
                vendor=None,
                billing_model="",
                match="none",
                currency="",
                prices=None,
                peak_rule=None,
                next_prices=None,
                effective_at=None,
                source="",
                source_url="",
                fetched_at="",
                parser_version="",
                locked=False,
                stale=False,
                note="请求没有记录模型名，无法识别",
            )

        manual = self._manual_lookup(provider_id, channel.vendor, model_norm)
        if manual is not None:
            return self._from_manual(manual, raw, provider_id, model_norm)

        entry: dict | None = None
        reference_entry: dict | None = None
        match_kind = "none"
        registry = REG_NO_PUBLIC_PRICE
        note = ""
        if channel.official and channel.vendor:
            match = self.index.match(raw, channel.vendor)
            if match.ok and match.entry is not None:
                entry, match_kind = match.entry, match.kind
                registry = REG_MATCHED_ALIAS if match.kind == "alias" else REG_MATCHED_OFFICIAL
                note = f"{match.reason}；{channel.note}"
            else:
                other = self.index.match(raw, None)
                if other.ok:
                    registry = REG_AMBIGUOUS
                    note = (
                        f"渠道是 {channel.vendor} 官方，但模型名只在 {other.entry.get('provider')} "
                        "的目录里出现，不能确定计费模型"
                    )
                elif other.kind == "ambiguous":
                    registry = REG_AMBIGUOUS
                    note = other.reason
                else:
                    registry = REG_NO_PUBLIC_PRICE
                    note = f"{match.reason}；{channel.note}"
        else:
            match = self.index.match(raw, None)
            if match.ok and match.entry is not None:
                reference_entry = match.entry
                if channel.known:
                    registry = REG_THIRD_PARTY
                    note = f"渠道不是官方 API（{channel.note}），官方价仅作参考，未计入费用"
                else:
                    registry = REG_NEEDS_REVIEW
                    note = "无法确认渠道是否为官方 API，需要确认后才套用官方价"
                if not self.require_official_channel:
                    entry, match_kind = match.entry, match.kind
                    registry = (
                        REG_MATCHED_ALIAS if match.kind == "alias" else REG_MATCHED_OFFICIAL
                    )
                    note = f"配置允许未确认渠道使用官方价；{channel.note}"
            elif match.kind == "ambiguous":
                registry = REG_AMBIGUOUS
                note = match.reason
            else:
                registry = REG_NO_PUBLIC_PRICE
                note = f"{match.reason}；{channel.note}"

        reference = None
        if reference_entry is not None:
            reference = {
                "vendor": reference_entry.get("provider"),
                "model": reference_entry.get("model"),
                "currency": reference_entry.get("currency"),
                "prices": reference_entry.get("prices"),
                "source_url": reference_entry.get("source_url"),
                "fetched_at": reference_entry.get("fetched_at"),
                "parser_version": reference_entry.get("parser_version"),
            }

        if entry is not None:
            stale = entry.get("status") == "possibly_offline"
            provider_status = (
                self.sync_statuses.get(entry.get("provider"))
                or self.sync_statuses.get(str(entry.get("provider") or "").lower())
                or {}
            )
            if provider_status.get("ok") is False:
                stale = True
            display_registry = REG_SYNC_STALE if stale else registry
            return ResolvedPrice(
                status=STATUS_OFFICIAL,
                registry=display_registry,
                provider_id=provider_id,
                model_raw=raw,
                vendor=entry.get("provider"),
                billing_model=str(entry.get("model") or ""),
                match=match_kind,
                currency=str(entry.get("currency") or ""),
                prices=_per_token(schema.normalize_prices(entry.get("prices") or {}), entry.get("unit_tokens") or schema.DEFAULT_UNIT_TOKENS),
                peak_rule=entry.get("peak_rule"),
                next_prices=(
                    _per_token(schema.normalize_prices(entry.get("next_prices")), entry.get("unit_tokens") or schema.DEFAULT_UNIT_TOKENS)
                    if entry.get("next_prices")
                    else None
                ),
                effective_at=schema.parse_datetime(entry.get("effective_at")),
                source="official",
                source_url=str(entry.get("source_url") or ""),
                fetched_at=str(entry.get("fetched_at") or ""),
                parser_version=str(entry.get("parser_version") or ""),
                locked=bool(entry.get("locked")),
                stale=stale,
                note=note,
                reference=reference,
            )

        if self.allow_default and self.default_prices:
            return ResolvedPrice(
                status=STATUS_DEFAULT,
                registry=registry,
                provider_id=provider_id,
                model_raw=raw,
                vendor=channel.vendor,
                billing_model=model_norm,
                match="none",
                currency="CNY",
                prices=self.default_prices,
                peak_rule=None,
                next_prices=None,
                effective_at=None,
                source="default",
                source_url="",
                fetched_at="",
                parser_version="",
                locked=False,
                stale=False,
                note=(note + "；" if note else "") + "未匹配到官方价，按显式开启的默认价估算",
                reference=reference,
            )

        return ResolvedPrice(
            status=STATUS_UNPRICED,
            registry=registry,
            provider_id=provider_id,
            model_raw=raw,
            vendor=channel.vendor,
            billing_model=model_norm,
            match="none",
            currency="",
            prices=None,
            peak_rule=None,
            next_prices=None,
            effective_at=None,
            source="",
            source_url="",
            fetched_at="",
            parser_version="",
            locked=False,
            stale=False,
            note=note,
            reference=reference,
        )

    def _from_manual(
        self, item: dict, raw: str, provider_id: str, model_norm: str
    ) -> ResolvedPrice:
        try:
            prices = schema.normalize_prices(item.get("prices") or {})
        except schema.PriceSchemaError:
            prices = {}
        return ResolvedPrice(
            status=STATUS_MANUAL,
            registry=REG_MANUAL,
            provider_id=provider_id,
            model_raw=raw,
            vendor=None,
            billing_model=str(item.get("model") or model_norm),
            match="manual",
            currency=str(item.get("currency") or "CNY").upper(),
            prices=_per_token(prices, item.get("unit_tokens") or schema.DEFAULT_UNIT_TOKENS) if prices else None,
            peak_rule=item.get("peak_rule"),
            next_prices=None,
            effective_at=None,
            source=str(item.get("source") or "manual"),
            source_url=str(item.get("source_url") or ""),
            fetched_at=str(item.get("updated_at") or ""),
            parser_version="",
            locked=bool(item.get("locked")),
            stale=False,
            note=str(item.get("note") or ""),
        )

    # -------------------------------------------------------------- 计费
    def _use_rule(self, resolved: ResolvedPrice, at: datetime | None, basis: str) -> str:
        rule = resolved.peak_rule
        has_rule = bool(rule and rule.get("windows")) and rule.get("enabled", True) is not False
        if basis == "list":
            return "peak" if has_rule else "standard"
        if not has_rule:
            return "standard"
        if at is None:
            return "peak"
        return "peak" if is_peak(rule, at, self.holidays) else "offpeak"

    def _effective_prices(self, resolved: ResolvedPrice, at: datetime | None):
        if resolved.next_prices and resolved.effective_at:
            effective = resolved.effective_at
            if effective.tzinfo is None:
                effective = effective.replace(tzinfo=_LOCAL_TZ)
            now = at.replace(tzinfo=_LOCAL_TZ) if (at is not None and at.tzinfo is None) else at
            if now is not None and now >= effective:
                return resolved.next_prices
        return resolved.prices

    def cost(
        self,
        resolved: ResolvedPrice,
        miss: int,
        hit: int,
        out: int,
        at: datetime | None,
        basis: str = "official",
    ) -> float | None:
        """按解析好的价格算一次请求的费用；未计价返回 None。"""
        if not resolved.prices:
            return None
        prices = self._effective_prices(resolved, at)
        if not prices:
            return None
        band = self._use_rule(resolved, at, basis)
        unit: dict[str, float] = {}
        for item, tiers in prices.items():
            value = pick_tier(tiers, band)
            if value is not None:
                unit[item] = value
        if "input_miss" not in unit or "output" not in unit:
            return None
        hit_price = unit.get("input_hit", unit["input_miss"])
        cost = miss * unit["input_miss"] + hit * hit_price + out * unit["output"]
        factor = 1.0
        rule = resolved.peak_rule
        has_rule = bool(rule and rule.get("windows")) and rule.get("enabled", True) is not False
        if basis != "list" and not has_rule and self.legacy_factor is not None:
            try:
                factor = float(self.legacy_factor(at))
            except Exception:  # noqa: BLE001
                factor = 1.0
        return max(0.0, cost) * max(0.0, factor)

    def factor(self, resolved: ResolvedPrice, at: datetime | None, basis: str = "official") -> float:
        """这次请求的折扣系数（谷时 0.5 等），面板展示用。"""
        if not resolved.prices:
            return 1.0
        band = self._use_rule(resolved, at, basis)
        rule = resolved.peak_rule
        has_rule = bool(rule and rule.get("windows")) and rule.get("enabled", True) is not False
        if not has_rule and basis != "list" and self.legacy_factor is not None:
            try:
                return float(self.legacy_factor(at))
            except Exception:  # noqa: BLE001
                return 1.0
        if not has_rule:
            return 1.0
        prices = self._effective_prices(resolved, at) or {}
        peak = pick_tier((prices.get("input_miss") or {}), "peak")
        off = pick_tier((prices.get("input_miss") or {}), "offpeak")
        if peak and off and band == "offpeak":
            return off / peak
        return 1.0

    def band(self, resolved: ResolvedPrice, at: datetime | None, basis: str = "official") -> str:
        return self._use_rule(resolved, at, basis)

    # -------------------------------------------------------------- 币种
    def convert(self, costs: dict[str, float]) -> dict | None:
        """把分币种费用按配置的汇率折算成展示币种；不能折算时返回 None。"""
        if not costs:
            return None
        target = self.display_currency
        rate = self.usd_cny_rate
        total = 0.0
        for currency, amount in costs.items():
            currency = str(currency or "").upper()
            if not amount:
                continue
            if currency == target:
                total += float(amount)
            elif currency == "USD" and target == "CNY" and rate:
                total += float(amount) * float(rate)
            elif currency == "CNY" and target == "USD" and rate:
                total += float(amount) / float(rate)
            else:
                return None
        return {"currency": target, "amount": round(total, 6)}


def legacy_manual_items(raw_config: dict | None) -> list[dict]:
    """把旧配置里的 ``model_prices``（{model: {miss, hit, out}}）转成手工价条目。"""
    if not raw_config:
        return []
    items: list[dict] = []
    for model, value in raw_config.items():
        if not isinstance(value, dict):
            continue
        prices: dict[str, dict[str, float]] = {}
        if "miss" in value:
            prices["input_miss"] = {"standard": value["miss"]}
        if "hit" in value:
            prices["input_hit"] = {"standard": value["hit"]}
        if "out" in value:
            prices["output"] = {"standard": value["out"]}
        if not prices:
            continue
        try:
            prices = schema.normalize_prices(prices)
        except schema.PriceSchemaError:
            continue
        name = str(model).strip()
        items.append(
            {
                "id": normalize_model(name),
                "model": name,
                "provider_id": "",
                "currency": "CNY",
                "unit_tokens": schema.DEFAULT_UNIT_TOKENS,
                "prices": prices,
                "locked": False,
                "source": "config",
                "note": "来自插件配置 model_prices",
            }
        )
    return items
