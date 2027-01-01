"""中国法定节假日表（国务院公告口径），供峰谷计价使用。

holiday-cn 每天抓取国务院办公厅的放假通知，按年发布 JSON（``days[].isOffDay``
为 true 是放假，false 是调休上班）。插件内置最近几年的快照做离线兜底，后台
每天同步当年和次年；GitHub 镜像不可达时回退到 timor.tech 的免费节假日 API
（同口径，已与 holiday-cn 数据核对），仍失败则保留内置快照和上一版文件。
手工配置的 ``peak_holidays`` / ``peak_workdays`` 由调用方叠加，不在这里处理。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .sync import fetch_with_deadline

SOURCE = "https://github.com/NateScarlet/holiday-cn"
MIRRORS = (
    "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/{year}.json",
    "https://cdn.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    # 国内网络访问 GitHub 镜像不稳定时兜底；数据与 holiday-cn 同为国务院公告口径
    "https://timor.tech/api/holiday/year/{year}/",
)
USER_AGENT = "astrbot-plugin-ctx-view/1.5 (+https://github.com/kkbeee/astrbot_plugin_ctx_view)"
BUILTIN_FILE = Path(__file__).with_name("cn_holidays.json")
STATUS_FILE = "status.json"
_BUILTIN_CACHE: dict[int, dict] | None = None


class YearNotPublished(ValueError):
    """上游还没有这一年的放假安排（通常还没到国务院发公告的时候）。

    继承 ValueError：年份数据文件加载时按坏数据处理，不往外抛。
    """


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _http_fetch(url: str, *, timeout: float, retries: int, cache_dir: Path | None = None):
    attempts = max(1, int(retries) + 1)
    last: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "replace"), {"status": response.status}
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise YearNotPublished(f"HTTP {exc.code}") from exc
            last = exc
            if exc.code != 304 and exc.code < 500 and exc.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
        if attempt + 1 < attempts:
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"抓取失败：{type(last).__name__}: {last}")


def _from_timor(payload: dict, year: int | None) -> dict:
    """timor.tech 免费节假日 API：{"code":0,"holiday":{"01-01":{...}}}；空对象表示未发布。"""
    code = payload.get("code", 0)
    if code not in (0, "0", None):
        raise ValueError(f"节假日接口返回错误：{code}")
    converted = []
    for key, item in (payload.get("holiday") or {}).items():
        if not isinstance(item, dict):
            continue
        date_text = str(item.get("date") or "").strip()
        if not date_text:
            date_text = f"{year or payload.get('year') or ''}-{str(key)[:5]}"
        converted.append(
            {
                "name": str(item.get("name") or ""),
                "date": date_text,
                "isOffDay": bool(item.get("holiday")),
            }
        )
    return {"year": year or payload.get("year"), "papers": [], "days": converted}


def parse_year(payload: Any, year: int | None = None) -> dict:
    """把 holiday-cn / timor.tech 的单年数据规整成 {year, papers, days, holidays, workdays}。"""
    if not isinstance(payload, dict):
        raise ValueError("节假日数据必须是对象")
    if "days" not in payload and isinstance(payload.get("holiday"), dict):
        payload = _from_timor(payload, year)
    raw_days = payload.get("days")
    if raw_days is None or not isinstance(raw_days, list):
        raise ValueError("节假日数据缺少 days")
    if not raw_days:
        # holiday-cn 对还没公布的年份会放一个 days 为空的占位文件
        raise YearNotPublished("这一年的放假安排尚未发布")
    try:
        declared = int(payload.get("year") or year or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("year 不是整数") from exc
    if year and declared and declared != int(year):
        raise ValueError(f"年份不一致：期望 {year}，数据写的是 {declared}")
    days: dict[str, dict] = {}
    for item in raw_days:
        if not isinstance(item, dict):
            continue
        text = str(item.get("date") or "").strip()
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            continue
        off = item.get("isOffDay")
        if not isinstance(off, bool):
            continue
        days[text] = {"name": str(item.get("name") or ""), "date": text, "isOffDay": off}
    if not days:
        raise ValueError("节假日数据里没有有效日期")
    ordered = [days[key] for key in sorted(days)]
    return {
        "year": declared or year or int(ordered[0]["date"][:4]),
        "papers": [str(url) for url in (payload.get("papers") or []) if str(url).strip()],
        "days": ordered,
        "holidays": [day["date"] for day in ordered if day["isOffDay"]],
        "workdays": [day["date"] for day in ordered if not day["isOffDay"]],
    }


def load_builtin() -> dict[int, dict]:
    """内置的放假安排快照（随插件发布，覆盖最近几个年份）。"""
    global _BUILTIN_CACHE
    if _BUILTIN_CACHE is not None:
        return _BUILTIN_CACHE
    result: dict[int, dict] = {}
    try:
        raw = json.loads(BUILTIN_FILE.read_text(encoding="utf-8"))
        for key, value in (raw.get("years") or {}).items():
            try:
                result[int(key)] = parse_year(value, int(key))
            except (TypeError, ValueError):
                continue
    except (OSError, ValueError):
        pass
    _BUILTIN_CACHE = result
    return result


class HolidayStore:
    """内置快照 + 同步下来的单年 JSON；同步文件优先于内置。"""

    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir) / "cn_holidays"

    def _year_path(self, year: int) -> Path:
        return self.dir / f"{int(year)}.json"

    def load(self) -> dict[int, dict]:
        result: dict[int, dict] = {}
        result.update(load_builtin())
        if self.dir.is_dir():
            for path in sorted(self.dir.glob("*.json")):
                if path.name == STATUS_FILE:
                    continue
                try:
                    year = int(path.stem)
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    result[year] = parse_year(payload, year)
                except (OSError, ValueError, TypeError):
                    continue
        return result

    def synced_years(self) -> list[int]:
        if not self.dir.is_dir():
            return []
        years: list[int] = []
        for path in self.dir.glob("*.json"):
            if path.name == STATUS_FILE:
                continue
            try:
                years.append(int(path.stem))
            except ValueError:
                continue
        return sorted(years)

    def save(self, entry: dict) -> bool:
        """写入单年数据，返回内容是否有变化。"""
        year = int(entry["year"])
        path = self._year_path(year)
        body = {
            "year": year,
            "papers": list(entry.get("papers") or []),
            "days": list(entry.get("days") or []),
        }
        text = json.dumps(body, ensure_ascii=False, indent=2) + "\n"
        try:
            if path.is_file() and path.read_text(encoding="utf-8") == text:
                return False
        except OSError:
            pass
        self.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return True

    def status(self) -> dict:
        try:
            data = json.loads((self.dir / STATUS_FILE).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_status(self, status: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            (self.dir / STATUS_FILE).write_text(
                json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError:
            pass


def mirrors_for(year: int, template: str = "") -> list[str]:
    """单年数据的抓取地址；自定义模板留空时用 holiday-cn 的两个镜像。"""
    template = str(template or "").strip()
    if template:
        return [template.format(year=int(year))]
    return [pattern.format(year=int(year)) for pattern in MIRRORS]


def sync_year(
    year: int,
    *,
    timeout: float = 15,
    retries: int = 2,
    template: str = "",
    fetcher=None,
    hard_timeout: float | None = None,
) -> dict:
    """抓取单年数据。

    返回 ``{"year", "status", "entry"?, "url"?, "errors"?}``，status 是
    ``ok`` / ``unpublished`` / ``failed``。``fetcher`` 供测试注入，签名与
    ``pricing.sync.fetch_text`` 相同；默认带硬超时抓取，避免网络卡住同步。
    """
    errors: list[str] = []
    for url in mirrors_for(year, template):
        try:
            if fetcher is not None:
                text, _ = fetcher(url, timeout=timeout, retries=retries, cache_dir=None)
            else:
                text, _ = fetch_with_deadline(
                    _http_fetch, url, timeout=timeout, retries=retries, hard_timeout=hard_timeout
                )
        except YearNotPublished as exc:
            return {"year": int(year), "status": "unpublished", "url": url, "note": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 一个镜像失败就换下一个
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
            continue
        try:
            entry = parse_year(json.loads(text), int(year))
        except YearNotPublished as exc:
            return {"year": int(year), "status": "unpublished", "url": url, "note": str(exc)}
        except (TypeError, ValueError) as exc:
            errors.append(f"{url}: 数据格式不对（{exc}）")
            continue
        return {"year": int(year), "status": "ok", "entry": entry, "url": url}
    return {"year": int(year), "status": "failed", "errors": errors}


def sync(
    store: HolidayStore,
    years: list[int] | tuple[int, ...],
    *,
    timeout: float = 15,
    retries: int = 2,
    template: str = "",
    fetcher=None,
    hard_timeout: float | None = None,
) -> dict:
    """同步若干个年份，写文件并更新状态文件。"""
    previous = dict(store.status().get("years") or {})
    report: dict[str, dict] = {}
    for year in sorted({int(value) for value in years}):
        try:
            result = sync_year(
                year,
                timeout=timeout,
                retries=retries,
                template=template,
                fetcher=fetcher,
                hard_timeout=hard_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - 同步失败不影响已有数据
            result = {"year": year, "status": "failed", "errors": [f"{type(exc).__name__}: {exc}"]}
        item: dict = {"status": result["status"], "checked_at": _now()}
        if result["status"] == "ok":
            entry = result["entry"]
            item.update(
                {
                    "url": result["url"],
                    "papers": entry.get("papers") or [],
                    "holidays": len(entry.get("holidays") or []),
                    "workdays": len(entry.get("workdays") or []),
                    "changed": store.save(entry),
                }
            )
        elif result["status"] == "unpublished":
            item.update({"note": "国务院尚未发布这一年的放假安排"})
        else:
            item.update({"errors": result.get("errors") or ["未知错误"]})
        report[str(year)] = item
    summary = {
        "ok": all(item["status"] != "failed" for item in report.values()),
        "last_run_at": _now(),
        "years": report,
    }
    store.save_status({"last_run_at": summary["last_run_at"], "years": {**previous, **report}})
    return summary
