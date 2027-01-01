"""模型账本的价格记录 Schema 与校验。

纯标准库，不 import astrbot，命令行、插件与离线测试共用。

一条官方价格记录（``entry``）的形状见 README「价格目录」一节，核心字段：

    provider / model / aliases / currency / unit_tokens / prices / peak_rule /
    source_url / fetched_at / parser_version / status

``prices`` 支持两种写法：直接写数字（等价于 ``standard`` 档）或写
``{"peak": 0.3, "offpeak": 0.15}`` 这样的分时档位。单位统一为
「每 unit_tokens 个 token 的价格」，缺省是每 100 万 token，与厂商定价页一致。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_UNIT_TOKENS = 1_000_000

# 计费项：前三项是账本实际会算的，后面的先只进目录（AstrBot 请求表没有对应用量）
CORE_ITEMS = ("input_miss", "input_hit", "output")
OPTIONAL_ITEMS = (
    "cache_write_5m",
    "cache_write_1h",
    "reasoning_output",
    "request",
)
PRICE_ITEMS = CORE_ITEMS + OPTIONAL_ITEMS
TIERS = ("standard", "peak", "offpeak")
CURRENCIES = ("USD", "CNY", "EUR", "JPY", "HKD", "GBP")
STATUSES = ("active", "possibly_offline", "retired")


class PriceSchemaError(ValueError):
    """价格记录不符合 Schema。"""


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool):
        raise PriceSchemaError(f"{what} 不是数字：{value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise PriceSchemaError(f"{what} 不是数字：{value!r}") from exc
    if not math.isfinite(number) or number < 0:
        raise PriceSchemaError(f"{what} 必须是非负有限数：{value!r}")
    return number


def normalize_prices(raw: Any) -> dict[str, dict[str, float]]:
    """把价格字段整理成 ``{item: {tier: 价格}}``，单位沿用记录里的 unit_tokens。"""
    if not isinstance(raw, dict) or not raw:
        raise PriceSchemaError("prices 必须是非空对象")
    result: dict[str, dict[str, float]] = {}
    for item, value in raw.items():
        if item not in PRICE_ITEMS:
            continue
        if isinstance(value, dict):
            tiers: dict[str, float] = {}
            for tier, number in value.items():
                if tier not in TIERS:
                    raise PriceSchemaError(f"{item} 的档位 {tier!r} 不受支持")
                tiers[str(tier)] = _number(number, f"{item}.{tier}")
        else:
            tiers = {"standard": _number(value, item)}
        if not tiers:
            raise PriceSchemaError(f"{item} 没有价格")
        result[str(item)] = tiers
    if not result:
        raise PriceSchemaError("prices 里没有可识别的计费项")
    return result


def normalize_aliases(raw: Any) -> list[str]:
    """别名去重、去空，保持原始大小写（匹配时统一转小写）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise PriceSchemaError("aliases 必须是字符串数组")
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


def validate_peak_rule(rule: Any) -> list[str]:
    """检查峰谷规则；返回错误列表，空列表表示合法。"""
    if rule is None:
        return []
    if not isinstance(rule, dict):
        return ["peak_rule 必须是对象或 null"]
    errors: list[str] = []
    windows = rule.get("windows")
    if windows is not None:
        if not isinstance(windows, list):
            errors.append("peak_rule.windows 必须是数组")
        else:
            for window in windows:
                if (
                    not isinstance(window, (list, tuple))
                    or len(window) != 2
                    or not all(isinstance(part, str) for part in window)
                ):
                    errors.append("peak_rule.windows 的每一项必须是 [开始, 结束]")
                    break
    weekdays = rule.get("weekdays")
    if weekdays is not None:
        if not isinstance(weekdays, list) or not all(
            isinstance(day, int) and 1 <= day <= 7 for day in weekdays
        ):
            errors.append("peak_rule.weekdays 必须是 1-7 的整数数组")
    for key in ("holidays", "workdays"):
        dates = rule.get(key)
        if dates is None:
            continue
        if not isinstance(dates, list) or not all(
            isinstance(day, str) and len(day) == 10 for day in dates
        ):
            errors.append(f"peak_rule.{key} 必须是 YYYY-MM-DD 字符串数组")
    if rule.get("timezone") is not None and not isinstance(rule.get("timezone"), str):
        errors.append("peak_rule.timezone 必须是字符串")
    if rule.get("enabled") is not None and not isinstance(rule.get("enabled"), bool):
        errors.append("peak_rule.enabled 必须是布尔值")
    return errors


def validate_entry(entry: Any) -> list[str]:
    """检查一条价格记录，返回错误列表（空表示通过）。

    价格项只要求 ``input_miss`` 与 ``output``；缺 ``input_hit`` 时按未命中价计，
    这比直接当 0 更保守，也会在详情里标注。
    """
    if not isinstance(entry, dict):
        return ["价格记录必须是对象"]
    errors: list[str] = []
    for key in ("provider", "model"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key} 必须是非空字符串")
    currency = entry.get("currency")
    if currency not in CURRENCIES:
        errors.append(f"currency 必须是 {list(CURRENCIES)} 之一")
    unit = entry.get("unit_tokens", DEFAULT_UNIT_TOKENS)
    if isinstance(unit, bool) or not isinstance(unit, (int, float)) or unit <= 0:
        errors.append("unit_tokens 必须是正数")
    prices = entry.get("prices")
    if not isinstance(prices, dict) or not prices:
        errors.append("prices 必须是非空对象")
    else:
        try:
            normalized = normalize_prices(prices)
        except PriceSchemaError as exc:
            errors.append(str(exc))
        else:
            if "input_miss" not in normalized:
                errors.append("prices 缺少 input_miss")
            if "output" not in normalized:
                errors.append("prices 缺少 output")
            for item, tiers in normalized.items():
                for tier, number in tiers.items():
                    if not math.isfinite(number) or number < 0:
                        errors.append(f"{item}.{tier} 不是非负有限数")
    errors.extend(validate_peak_rule(entry.get("peak_rule")))
    if entry.get("next_prices") is not None:
        try:
            normalize_prices(entry.get("next_prices"))
        except PriceSchemaError as exc:
            errors.append(f"next_prices: {exc}")
    try:
        normalize_aliases(entry.get("aliases"))
    except PriceSchemaError as exc:
        errors.append(str(exc))
    status = entry.get("status", "active")
    if status not in STATUSES:
        errors.append(f"status 必须是 {list(STATUSES)} 之一")
    for key in ("source_url", "source_type", "parser_version"):
        value = entry.get(key)
        if value is not None and not isinstance(value, str):
            errors.append(f"{key} 必须是字符串")
    if entry.get("fetched_at") is not None and parse_datetime(entry["fetched_at"]) is None:
        errors.append("fetched_at 不是可解析的时间")
    if entry.get("effective_at") is not None and parse_datetime(entry["effective_at"]) is None:
        errors.append("effective_at 不是可解析的时间")
    return errors


def normalize_entry(entry: dict) -> dict:
    """校验并整理一条记录，返回干净的新对象。"""
    errors = validate_entry(entry)
    if errors:
        raise PriceSchemaError("；".join(errors))
    cleaned = dict(entry)
    cleaned["provider"] = str(entry["provider"]).strip().lower()
    cleaned["model"] = str(entry["model"]).strip()
    cleaned["currency"] = entry["currency"]
    cleaned["unit_tokens"] = int(entry.get("unit_tokens") or DEFAULT_UNIT_TOKENS)
    cleaned["prices"] = normalize_prices(entry["prices"])
    if entry.get("next_prices") is not None:
        cleaned["next_prices"] = normalize_prices(entry["next_prices"])
    cleaned["aliases"] = normalize_aliases(entry.get("aliases"))
    cleaned["status"] = entry.get("status", "active")
    cleaned["locked"] = bool(entry.get("locked", False))
    cleaned["channel"] = entry.get("channel", "official")
    peak_rule = entry.get("peak_rule")
    if peak_rule is not None:
        cleaned["peak_rule"] = {
            key: value
            for key, value in peak_rule.items()
            if value is not None
        }
    if cleaned.get("fetched_at") is None:
        cleaned.pop("fetched_at", None)
    return cleaned


def entry_key(entry: dict) -> str:
    """目录内唯一键：provider + 归一化模型名。"""
    return f"{str(entry.get('provider') or '').strip().lower()}:{str(entry.get('model') or '').strip().lower()}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(entry: dict) -> str:
    """对价格相关字段取哈希，用于判断同步内容是否变化。"""
    relevant = {
        key: entry.get(key)
        for key in (
            "provider",
            "model",
            "aliases",
            "currency",
            "unit_tokens",
            "prices",
            "peak_rule",
            "next_prices",
            "effective_at",
        )
    }
    return "sha256:" + hashlib.sha256(canonical_json(relevant).encode("utf-8")).hexdigest()


def parse_datetime(value: Any) -> datetime | None:
    """解析 ISO 时间或 ``YYYY-MM-DD``；带时区时保留时区。"""
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def now_iso() -> str:
    """本地时区带偏移的 ISO 时间，例如 2026-12-27T01:30:00+08:00。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def prices_equal(left: dict, right: dict) -> bool:
    """比较两条记录的价格与计价口径是否一致（浮点按 1e-9 容差）。"""
    def flat(prices: dict) -> dict:
        out = {}
        for item, tiers in normalize_prices(prices).items():
            for tier, number in tiers.items():
                out[f"{item}.{tier}"] = round(float(number), 9)
        return out

    left_flat, right_flat = flat(left or {}), flat(right or {})
    return left_flat == right_flat
