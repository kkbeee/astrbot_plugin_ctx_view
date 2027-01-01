"""模型账本核心逻辑的离线测试。

用 pytest 或 ``python -m unittest`` 都可以跑：

    python -m pytest tests
    python -m unittest discover -s tests

夹具是 2026-12-27 抓取的官方定价页（DeepSeek / Kimi / 智谱 / Google）与
一个按 AstrBot ``chat_request_stats`` 结构造的小数据库，不联网。
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from model_registry import ChannelResolver  # noqa: E402
from model_stats import Ledger, compare_csv, detail_csv  # noqa: E402
from price_book import PriceBook, legacy_manual_items  # noqa: E402
from pricing import cn_holidays, schema  # noqa: E402
from pricing.adapters import get_adapter  # noqa: E402
from pricing.catalog import CatalogStore, load_sources  # noqa: E402
from pricing.sync import diff_entries, max_change_ratio, merge_entry, run_sync  # noqa: E402

FIXTURES = Path(__file__).with_name("fixtures")

FIXTURE_BY_URL = {
    "https://api-docs.deepseek.com/quick_start/pricing": "deepseek_pricing.html",
    "https://platform.kimi.com/docs/pricing/chat": "kimi_pricing.html",
    "https://ai.google.dev/gemini-api/docs/pricing": "gemini_pricing.html",
    "https://docs.bigmodel.cn/cn/guide/start/pricing.md": "zhipu_pricing.md",
}


def fixture_fetch(url, **_kwargs):
    name = FIXTURE_BY_URL.get(url)
    if name is None:
        raise AssertionError(f"没有为 {url} 准备夹具")
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace"), {"unchanged": False}


def make_store(prefix: str = "ledger-test-") -> CatalogStore:
    return CatalogStore(tempfile.mkdtemp(prefix=prefix))


def write_config(directory: str | Path) -> Path:
    path = Path(directory) / "cmd_config.json"
    path.write_text(
        json.dumps(
            {
                "provider_sources": [
                    {"id": "deepseek", "api_base": "https://api.deepseek.com/v1"},
                    {"id": "relay", "api_base": "https://relay.example.com/v1"},
                    {"id": "google", "api_base": "https://generativelanguage.googleapis.com/"},
                ],
                "provider": [
                    {"id": "deepseek/deepseek-flash", "provider_source_id": "deepseek", "model": "deepseek-flash"},
                    {"id": "relay/kimi-k3", "provider_source_id": "relay", "model": "kimi-k3"},
                    {"id": "google/gemini-3.8-flash", "provider_source_id": "google", "model": "gemini-3.8-flash"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def make_book(store: CatalogStore, config_path: Path | None = None, **kwargs) -> PriceBook:
    resolver = ChannelResolver(config_path, load_sources())
    return PriceBook(store.entries(), resolver=resolver, **kwargs)


def deepseek_cost(miss: int, hit: int, out: int, *, peak: bool) -> float:
    unit = {"peak": 1.0, "offpeak": 0.5}[("peak" if peak else "offpeak")]
    return (miss * 0.3 + hit * 0.006 + out * 1.2) / 1_000_000 * unit


class SchemaTests(unittest.TestCase):
    def test_builtin_entries_are_valid(self):
        store = make_store()
        entries = store.builtin()["entries"]
        self.assertGreaterEqual(len(entries), 10)
        for entry in entries:
            self.assertEqual(schema.validate_entry(entry), [], entry.get("model"))

    def test_flat_prices_normalize_to_standard_tier(self):
        prices = schema.normalize_prices({"input_miss": 1, "output": {"peak": 2, "offpeak": 1}})
        self.assertEqual(prices["input_miss"], {"standard": 1.0})
        self.assertEqual(prices["output"], {"peak": 2.0, "offpeak": 1.0})

    def test_rejects_negative_and_incomplete_entries(self):
        base = {
            "provider": "demo",
            "model": "m",
            "currency": "USD",
            "prices": {"input_miss": 1, "output": 2},
        }
        self.assertEqual(schema.validate_entry(base), [])
        broken = dict(base, prices={"input_miss": -1, "output": 2})
        self.assertTrue(schema.validate_entry(broken))
        self.assertTrue(schema.validate_entry(dict(base, currency="XYZ")))
        self.assertTrue(schema.validate_entry(dict(base, prices={"input_miss": 1})))

    def test_builtin_aliases_patch_existing_local_catalog(self):
        store = make_store()
        stripped = []
        for entry in store.builtin()["entries"]:
            clean = dict(entry)
            clean["aliases"] = []
            stripped.append(clean)
        store.publish(stripped, version="test-builtin-aliases")
        entries = {schema.entry_key(entry): entry for entry in store.effective()["entries"]}
        self.assertIn("deepseek-v4.1-flash", entries["deepseek:deepseek-flash"]["aliases"])
        self.assertIn("gemini-4-argon", entries["google:gemini-4-carbon"]["aliases"])


class AdapterTests(unittest.TestCase):
    def parse(self, adapter: str, fixture: str, provider: str):
        text = (FIXTURES / fixture).read_text(encoding="utf-8", errors="replace")
        return {
            item.model: item
            for item in get_adapter(adapter).parse(
                text, {"provider": provider, "pricing_urls": ["https://example.test/"]}
            )
        }

    def test_deepseek_parses_peak_offpeak_and_aliases(self):
        items = self.parse("vendor_deepseek", "deepseek_pricing.html", "deepseek")
        self.assertEqual(set(items), {"deepseek-flash", "deepseek-v4-pro"})
        flash = items["deepseek-flash"]
        self.assertEqual(flash.prices["input_miss"], {"peak": 0.3, "offpeak": 0.15})
        self.assertEqual(flash.prices["input_hit"], {"peak": 0.006, "offpeak": 0.003})
        self.assertEqual(flash.prices["output"], {"peak": 1.2, "offpeak": 0.6})
        self.assertIn("deepseek-v4.1-flash", flash.aliases)
        self.assertEqual(set(flash.aliases), {"deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek-v4.1-flash"})
        self.assertEqual(flash.peak_rule["windows"], [["01:00", "04:00"], ["06:00", "10:00"]])
        self.assertEqual(flash.peak_rule["timezone"], "UTC")
        self.assertTrue(flash.peak_rule["exclude_cn_public_holidays"])
        self.assertEqual(items["deepseek-v4-pro"].prices["input_miss"], {"peak": 1.32, "offpeak": 0.66})

    def test_kimi_parses_cache_write_tiers(self):
        items = self.parse("vendor_kimi", "kimi_pricing.html", "moonshot")
        self.assertIn("kimi-k3.1-pro", items)
        pro = items["kimi-k3.1-pro"]
        self.assertEqual(pro.currency, "CNY")
        self.assertEqual(pro.prices["input_miss"], {"standard": 13.0})
        self.assertEqual(pro.prices["input_hit"], {"standard": 1.3})
        self.assertEqual(pro.prices["cache_write_5m"], {"standard": 13.0})
        self.assertEqual(pro.prices["cache_write_1h"], {"standard": 26.0})
        self.assertEqual(items["kimi-k3.1-pro-highspeed"].prices["output"], {"standard": 136.0})

    def test_google_parses_scheduled_price_and_model_ids(self):
        items = self.parse("vendor_google", "gemini_pricing.html", "google")
        self.assertIn("gemini-3.8-flash", items)
        self.assertIn("gemini-helium", items)
        flash = items["gemini-3.8-flash"]
        self.assertEqual(flash.prices["input_miss"], {"standard": 0.75})
        self.assertEqual(flash.next_prices["input_miss"], {"standard": 1.5})
        self.assertTrue(flash.effective_at.startswith("2027-01-01"))

    def test_google_raw_html_tables_variant(self):
        text = (FIXTURES / "gemini_pricing_raw_tables.html").read_text(encoding="utf-8", errors="replace")
        items = {
            item.model: item
            for item in get_adapter("vendor_google").parse(
                text, {"provider": "google", "pricing_urls": ["https://example.test/"]}
            )
        }
        self.assertEqual(items["gemini-3.8-flash"].prices["input_miss"], {"standard": 0.75})
        self.assertEqual(items["gemini-helium"].prices["output"], {"standard": 7.5})

    def test_zhipu_markdown_tables(self):
        items = self.parse("generic_document", "zhipu_pricing.md", "zhipu")
        flash = items["glm-5.3-flash"]
        self.assertEqual(flash.currency, "CNY")
        self.assertEqual(flash.prices["input_miss"], {"standard": 0.8})
        self.assertEqual(flash.prices["input_hit"], {"standard": 0.23})
        self.assertEqual(flash.prices["output"], {"standard": 2.8})

    def test_garbage_page_raises_instead_of_empty_prices(self):
        with self.assertRaises(Exception):
            get_adapter("vendor_deepseek").parse(
                "<html><body>nothing here</body></html>",
                {"provider": "deepseek", "pricing_urls": ["https://example.test/"]},
            )


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.sources = load_sources()

    def sync(self, **kwargs):
        kwargs.setdefault("fetch", fixture_fetch)
        return run_sync(self.store, self.sources, **kwargs)

    def test_first_sync_publishes_local_catalog(self):
        summary = self.sync()
        self.assertEqual(summary["sources_ok"], 4, summary["sources"])
        self.assertEqual(summary["sources_failed"], 0, summary["sources"])
        self.assertIsNotNone(summary["published_version"])
        meta = self.store.meta()
        self.assertEqual(meta["models_total"], len(self.store.entries()))
        self.assertGreater(meta["models_total"], 16)
        self.assertEqual(meta["providers_total"], 4)
        self.assertEqual(summary["candidates"], 0)

    def test_second_identical_sync_is_noop(self):
        self.sync()
        version = self.store.meta()["catalog_version"]
        summary = self.sync()
        self.assertIsNone(summary["published_version"])
        self.assertEqual(summary["candidates"], 0)
        self.assertEqual(self.store.meta()["catalog_version"], version)

    def test_price_change_goes_to_candidates_until_applied(self):
        self.sync()
        changed = (FIXTURES / "kimi_pricing.html").read_text(encoding="utf-8", errors="replace")
        changed = changed.replace("`¥13.00 / MTok`", "`¥14.00 / MTok`")
        summary = run_sync(
            self.store, self.sources, fetch=lambda url, **_: (changed, {"unchanged": False}) if "kimi" in url else fixture_fetch(url)
        )
        self.assertEqual(summary["candidates"], 1, summary)
        candidate = self.store.candidates()[0]
        self.assertEqual(candidate["kind"], "price_change")
        self.assertEqual(candidate["provider"], "moonshot")
        change = next(c for c in candidate["changes"] if c["item"] == "input_miss")
        self.assertEqual((change["old"], change["new"]), (13.0, 14.0))
        # 尚未确认，目录里还是旧价
        self.assertEqual(
            next(e for e in self.store.entries() if e["model"] == "kimi-k3.1-pro")["prices"]["input_miss"]["standard"],
            13.0,
        )
        ok, _ = self.store.apply_candidate(candidate["id"])
        self.assertTrue(ok)
        self.assertEqual(
            next(e for e in self.store.entries() if e["model"] == "kimi-k3.1-pro")["prices"]["input_miss"]["standard"],
            14.0,
        )

    def test_auto_fill_can_be_disabled(self):
        summary = self.sync(auto_fill_new_models=False)
        kinds = {item["kind"] for item in self.store.candidates()}
        self.assertIn("new_model", kinds)
        self.assertGreater(summary["candidates"], 0)

    def test_auto_apply_small_change_but_flag_large_change(self):
        self.sync()
        small = (FIXTURES / "kimi_pricing.html").read_text(encoding="utf-8", errors="replace").replace(
            "`¥13.00 / MTok`", "`¥13.65 / MTok`"
        )
        run_sync(
            self.store,
            self.sources,
            fetch=lambda url, **_: (small, {"unchanged": False}) if "kimi" in url else fixture_fetch(url),
            auto_apply_updates=True,
        )
        pro = next(e for e in self.store.entries() if e["model"] == "kimi-k3.1-pro")
        self.assertEqual(pro["prices"]["input_miss"]["standard"], 13.65)
        large = (FIXTURES / "kimi_pricing.html").read_text(encoding="utf-8", errors="replace").replace(
            "`¥13.00 / MTok`", "`¥20.00 / MTok`"
        )
        self.store.add_candidates([])
        run_sync(
            self.store,
            self.sources,
            fetch=lambda url, **_: (large, {"unchanged": False}) if "kimi" in url else fixture_fetch(url),
            auto_apply_updates=True,
        )
        flagged = [c for c in self.store.candidates() if c["provider"] == "moonshot"]
        self.assertTrue(flagged)
        self.assertTrue(flagged[0]["large_change"])

    def test_failed_source_keeps_previous_catalog(self):
        self.sync()
        version = self.store.meta()["catalog_version"]

        def failing(url, **kwargs):
            if "deepseek" in url:
                raise RuntimeError("network down")
            return fixture_fetch(url, **kwargs)

        summary = run_sync(self.store, self.sources, fetch=failing)
        self.assertEqual(summary["sources_failed"], 1)
        self.assertIsNone(summary["published_version"])
        self.assertEqual(self.store.meta()["catalog_version"], version)
        status = self.store.sync_status()["sources"]["deepseek"]
        self.assertFalse(status["ok"])
        self.assertIn("network down", status["last_error"])

    def test_hanging_source_is_cut_by_hard_timeout(self):
        def slow_fetch(url, **kwargs):
            if "deepseek" in url:
                time.sleep(5)
            return fixture_fetch(url, **kwargs)

        started = time.time()
        summary = run_sync(
            self.store,
            self.sources,
            fetch=slow_fetch,
            timeout=1,
            retries=0,
            hard_timeout=0.5,
        )
        self.assertLess(time.time() - started, 4)
        deepseek = next(item for item in summary["sources"] if item["provider"] == "deepseek")
        self.assertFalse(deepseek["ok"])
        self.assertIn("硬超时", deepseek["error"])
        self.assertEqual(summary["sources_failed"], 1)
        self.assertIsNotNone(summary["published_version"])

    def test_model_missing_from_source_marked_offline(self):
        self.sync()
        text = (FIXTURES / "kimi_pricing.html").read_text(encoding="utf-8", errors="replace")
        text = text.replace("children:`kimi-k3`", "children:`kimi-k3-renamed`")
        run_sync(
            self.store,
            self.sources,
            fetch=lambda url, **_: (text, {"unchanged": False}) if "kimi" in url else fixture_fetch(url),
        )
        entries = {e["model"]: e for e in self.store.entries()}
        self.assertEqual(entries["kimi-k3"]["status"], "possibly_offline")
        self.assertIn("kimi-k3-renamed", entries)

    def test_manual_price_is_not_touched_by_sync(self):
        self.store.set_manual(
            "deepseek-flash",
            {
                "model": "deepseek-flash",
                "currency": "CNY",
                "prices": {"input_miss": {"standard": 99}, "output": {"standard": 99}},
                "locked": True,
                "source": "manual",
            },
        )
        self.sync()
        self.assertEqual(self.store.manual_items()[0]["prices"]["input_miss"]["standard"], 99)
        book = make_book(
            self.store,
            write_config(tempfile.mkdtemp()),
            manual_items=self.store.manual_items(),
        )
        resolved = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        self.assertEqual(resolved.status, "manual")
        self.assertTrue(resolved.locked)
        self.assertEqual(resolved.currency, "CNY")

    def test_rollback_restores_previous_version(self):
        self.sync()
        changed = (FIXTURES / "kimi_pricing.html").read_text(encoding="utf-8", errors="replace").replace(
            "`¥13.00 / MTok`", "`¥13.65 / MTok`"
        )
        run_sync(
            self.store,
            self.sources,
            fetch=lambda url, **_: (changed, {"unchanged": False}) if "kimi" in url else fixture_fetch(url),
            auto_apply_updates=True,
        )
        versions = [v["version"] for v in self.store.versions()]
        self.assertGreaterEqual(len(versions), 2, versions)
        older = versions[-1]
        ok, new_version = self.store.rollback(older)
        self.assertTrue(ok)
        self.assertNotEqual(new_version, versions[0])
        self.assertEqual(self.store.meta()["catalog_version"], new_version)
        restored = next(e for e in self.store.entries() if e["model"] == "kimi-k3.1-pro")
        self.assertEqual(restored["prices"]["input_miss"]["standard"], 13.0)

    def test_diff_detects_scheduled_price_change(self):
        old = {
            "provider": "google",
            "model": "gemini-3.8-flash",
            "currency": "USD",
            "prices": {"input_miss": {"standard": 0.75}, "output": {"standard": 3.75}},
            "next_prices": {"input_miss": {"standard": 1.5}, "output": {"standard": 7.5}},
            "effective_at": "2027-01-01T00:00:00+00:00",
        }
        new = dict(old, next_prices={"input_miss": {"standard": 1.8}, "output": {"standard": 7.5}})
        changes = diff_entries(old, new)
        self.assertTrue(any(c["item"] == "next:input_miss" for c in changes))
        self.assertAlmostEqual(max_change_ratio(changes), 0.2, places=2)
        merged = merge_entry(old, {"provider": "google", "model": "gemini-3.8-flash", "currency": "USD",
                                   "prices": {"input_miss": {"standard": 0.75}, "output": {"standard": 3.75}}})
        self.assertEqual(merged["next_prices"], old["next_prices"])


class ChinaHolidayTests(unittest.TestCase):
    """中国法定节假日表、同步与峰谷规则。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cn-holiday-")
        self.store = make_store()
        self.config = write_config(self.tmp)

    def test_builtin_snapshot_covers_2027_notice(self):
        data = cn_holidays.load_builtin()
        self.assertIn(2024, data)
        self.assertIn(2027, data)
        entry = data[2027]
        self.assertTrue(any("gov.cn" in url for url in entry["papers"]))
        for day in ("2027-01-01", "2027-02-05", "2027-10-01"):
            self.assertIn(day, entry["holidays"])
        for day in ("2027-01-31", "2027-05-08", "2027-10-09"):
            self.assertIn(day, entry["workdays"])

    def test_parse_year_splits_holidays_and_makeup_workdays(self):
        payload = {
            "year": 2027,
            "papers": ["https://www.gov.cn/example"],
            "days": [
                {"name": "元旦", "date": "2027-01-01", "isOffDay": True},
                {"name": "补班", "date": "2027-01-31", "isOffDay": False},
                {"name": "脏数据", "date": "2027-13-40", "isOffDay": True},
            ],
        }
        entry = cn_holidays.parse_year(payload, 2027)
        self.assertEqual(entry["holidays"], ["2027-01-01"])
        self.assertEqual(entry["workdays"], ["2027-01-31"])

    def test_parse_timor_fallback_payload(self):
        payload = {
            "code": 0,
            "holiday": {
                "01-01": {"holiday": True, "name": "元旦", "date": "2027-01-01"},
                "01-31": {"holiday": False, "name": "春节前补班", "date": "2027-01-31"},
            },
        }
        entry = cn_holidays.parse_year(payload, 2027)
        self.assertEqual(entry["holidays"], ["2027-01-01"])
        self.assertEqual(entry["workdays"], ["2027-01-31"])

    def test_timor_empty_holiday_means_unpublished(self):
        with self.assertRaises(cn_holidays.YearNotPublished):
            cn_holidays.parse_year({"code": 0, "holiday": {}}, 2028)

    def test_synced_year_overrides_builtin_but_keeps_other_years(self):
        store = cn_holidays.HolidayStore(self.tmp)
        payload = {
            "year": 2027,
            "papers": [],
            "days": [{"name": "测试", "date": "2027-03-01", "isOffDay": True}],
        }
        entry = cn_holidays.parse_year(payload, 2027)
        self.assertTrue(store.save(entry))
        self.assertFalse(store.save(entry))
        merged = store.load()
        self.assertEqual(merged[2027]["holidays"], ["2027-03-01"])
        self.assertIn(2026, merged)
        self.assertEqual(store.synced_years(), [2027])

    def test_sync_falls_back_to_second_mirror_and_marks_unpublished_years(self):
        store = cn_holidays.HolidayStore(self.tmp)
        payload = {
            "year": 2027,
            "papers": ["p"],
            "days": [{"name": "测试", "date": "2027-03-01", "isOffDay": True}],
        }
        calls = []

        def fetcher(url, *, timeout, retries, cache_dir=None):
            calls.append(url)
            if "2028" in url:
                # holiday-cn 对尚未公布的年份会放一个 days 为空的占位文件
                return json.dumps({"year": 2028, "papers": [], "days": []}), {"status": 200}
            if "2029" in url:
                raise cn_holidays.YearNotPublished("HTTP 404")
            if url.startswith("https://raw.githubusercontent.com/"):
                raise RuntimeError("network down")
            return json.dumps(payload, ensure_ascii=False), {"status": 200}

        summary = cn_holidays.sync(store, [2027, 2028, 2029], fetcher=fetcher)
        self.assertEqual(summary["years"]["2027"]["status"], "ok")
        self.assertEqual(summary["years"]["2028"]["status"], "unpublished")
        self.assertEqual(summary["years"]["2029"]["status"], "unpublished")
        self.assertTrue(summary["ok"])
        self.assertEqual(sum(1 for url in calls if url.endswith("/2027.json")), 2)
        self.assertEqual(store.load()[2027]["holidays"], ["2027-03-01"])
        self.assertEqual(store.status()["years"]["2028"]["status"], "unpublished")

    def test_deepseek_holiday_is_offpeak_and_makeup_weekend_stays_offpeak(self):
        entry = cn_holidays.load_builtin()[2027]
        book = make_book(self.store, self.config, holidays=entry["holidays"])
        resolved = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        holiday = book.cost(resolved, 1000, 9000, 500, datetime(2027, 1, 1, 10, 0), "official")
        self.assertAlmostEqual(holiday, deepseek_cost(1000, 9000, 500, peak=False), places=9)
        weekday = book.cost(resolved, 1000, 9000, 500, datetime(2027, 1, 4, 10, 0), "official")
        self.assertAlmostEqual(weekday, deepseek_cost(1000, 9000, 500, peak=True), places=9)
        # 2027-01-31 是周日（春节前调休上班日）：DeepSeek 周末仍按谷价
        makeup = book.cost(resolved, 1000, 9000, 500, datetime(2027, 1, 31, 10, 0), "official")
        self.assertAlmostEqual(makeup, deepseek_cost(1000, 9000, 500, peak=False), places=9)

    def test_legacy_rule_uses_calendar_dates(self):
        from ctx_stats import build_offpeak

        entry = cn_holidays.load_builtin()[2027]
        off = build_offpeak(
            enabled=True,
            windows="09:00-12:00,14:00-18:00",
            weekdays="1-5",
            holidays=",".join(entry["holidays"]),
            workdays=",".join(entry["workdays"]),
        )
        self.assertFalse(off.is_peak(datetime(2027, 1, 1, 10, 0)))
        self.assertTrue(off.is_peak(datetime(2027, 1, 31, 10, 0)))


class PriceBookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = make_store()
        self.config = write_config(self.tmp)

    def test_official_exact_and_alias(self):
        book = make_book(self.store, self.config)
        exact = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        self.assertEqual((exact.status, exact.registry), ("official", "matched_official"))
        alias = book.resolve("deepseek-v4-flash", "deepseek/deepseek-flash")
        self.assertEqual((alias.status, alias.match), ("official", "alias"))
        self.assertEqual(alias.billing_model, "deepseek-flash")

    def test_peak_and_offpeak_cost_for_deepseek(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        monday_peak = datetime(2026, 12, 28, 10, 0)  # 周二 10:00 东八区 = 01:00 UTC 不在 01:00-04:00?
        # 2026-12-28 是周一，10:00 东八区 = 02:00 UTC，落在峰时
        peak = book.cost(resolved, 1000, 9000, 500, monday_peak, "official")
        offpeak = book.cost(resolved, 1000, 9000, 500, datetime(2026, 12, 26, 10, 0), "official")
        self.assertAlmostEqual(peak, deepseek_cost(1000, 9000, 500, peak=True), places=9)
        self.assertAlmostEqual(offpeak, deepseek_cost(1000, 9000, 500, peak=False), places=9)
        # 原价口径不打折
        list_peak = book.cost(resolved, 1000, 9000, 500, datetime(2026, 12, 26, 10, 0), "list")
        self.assertAlmostEqual(list_peak, deepseek_cost(1000, 9000, 500, peak=True), places=9)

    def test_holiday_list_turns_peak_into_offpeak(self):
        book = make_book(self.store, self.config, holidays=("2026-12-28",))
        resolved = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        cost = book.cost(resolved, 1000, 9000, 500, datetime(2026, 12, 28, 10, 0), "official")
        self.assertAlmostEqual(cost, deepseek_cost(1000, 9000, 500, peak=False), places=9)

    def test_third_party_channel_gets_reference_only(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("kimi-k3", "relay/kimi-k3")
        self.assertEqual(resolved.status, "unpriced")
        self.assertEqual(resolved.registry, "third_party_reference")
        self.assertIsNone(book.cost(resolved, 1000, 0, 1000, datetime(2026, 12, 22, 10, 0), "official"))
        self.assertIsNotNone(resolved.reference)
        self.assertEqual(resolved.reference["currency"], "CNY")

    def test_unknown_channel_needs_review_by_default(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("kimi-k3", "mystery-provider")
        self.assertEqual(resolved.status, "unpriced")
        self.assertEqual(resolved.registry, "needs_review")
        permissive = PriceBook(
            self.store.entries(),
            resolver=ChannelResolver(self.config, load_sources()),
            require_official_channel=False,
        )
        allowed = permissive.resolve("kimi-k3", "mystery-provider")
        self.assertEqual(allowed.status, "official")

    def test_default_price_only_when_explicitly_enabled(self):
        defaults = {"input_miss": {"standard": 2.0}, "input_hit": {"standard": 0.04}, "output": {"standard": 8.0}}
        factor = lambda _at: 0.5  # noqa: E731
        strict = PriceBook(
            self.store.entries(),
            resolver=ChannelResolver(self.config, load_sources()),
            default_prices=defaults,
            allow_default=False,
            legacy_factor=factor,
        )
        self.assertEqual(strict.resolve("some-unknown-model", "mystery").status, "unpriced")
        loose = PriceBook(
            self.store.entries(),
            resolver=ChannelResolver(self.config, load_sources()),
            default_prices=defaults,
            allow_default=True,
            legacy_factor=factor,
        )
        resolved = loose.resolve("some-unknown-model", "mystery")
        self.assertEqual(resolved.status, "default")
        cost = loose.cost(resolved, 1_000_000, 0, 0, datetime(2026, 12, 22, 22, 0), "official")
        self.assertAlmostEqual(cost, 2.0 * 0.5, places=9)
        full = loose.cost(resolved, 1_000_000, 0, 0, datetime(2026, 12, 22, 22, 0), "list")
        self.assertAlmostEqual(full, 2.0, places=9)

    def test_legacy_model_prices_become_manual_items(self):
        items = legacy_manual_items({"deepseek-reasoner": {"miss": 4, "hit": 0.04, "out": 16}})
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "deepseek-reasoner")
        self.assertEqual(items[0]["currency"], "CNY")
        book = make_book(self.store, self.config, manual_items=items)
        resolved = book.resolve("deepseek-reasoner", "deepseek/deepseek-reasoner")
        self.assertEqual((resolved.status, resolved.source), ("manual", "config"))

    def test_custom_manual_item_takes_priority_and_force_costs(self):
        items = [
            {
                "id": "deepseek-flash",
                "model": "deepseek-flash",
                "currency": "CNY",
                "unit_tokens": 1_000_000,
                "prices": {"input_miss": {"standard": 10}, "output": {"standard": 20}},
                "locked": True,
                "source": "manual",
            }
        ]
        book = make_book(self.store, self.config, manual_items=items)
        resolved = book.resolve("deepseek-flash", "deepseek/deepseek-flash")
        self.assertEqual((resolved.status, resolved.locked, resolved.currency), ("manual", True, "CNY"))
        cost = book.cost(resolved, 1_000_000, 0, 1_000_000, datetime(2026, 12, 28, 10, 0), "official")
        self.assertAlmostEqual(cost, 30.0, places=9)

    def test_next_prices_apply_after_effective_date(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("gemini-3.8-flash", "google/gemini-3.8-flash")
        before = book.cost(resolved, 1_000_000, 0, 0, datetime(2026, 12, 30, 12, 0), "official")
        after = book.cost(resolved, 1_000_000, 0, 0, datetime(2027, 1, 2, 12, 0), "official")
        self.assertAlmostEqual(before, 0.75, places=9)
        self.assertAlmostEqual(after, 1.5, places=9)
        self.assertAlmostEqual(book.factor(resolved, datetime(2027, 1, 2, 12, 0), "official"), 1.0)

    def test_empty_model_is_unidentified(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("", "deepseek/deepseek-flash")
        self.assertEqual((resolved.status, resolved.registry), ("unidentified", "unidentified"))

    def test_google_alias_for_renamed_model(self):
        book = make_book(self.store, self.config)
        resolved = book.resolve("gemini-4-helium", "google/gemini-4-helium")
        self.assertEqual((resolved.status, resolved.match), ("official", "alias"))
        self.assertEqual(resolved.billing_model, "gemini-helium")

    def test_deepseek_version_and_google_deprecated_aliases(self):
        book = make_book(self.store, self.config)
        deepseek = book.resolve("deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash")
        self.assertEqual((deepseek.status, deepseek.match), ("official", "alias"))
        self.assertEqual(deepseek.billing_model, "deepseek-flash")
        gemini = book.resolve("gemini-4-argon", "google/gemini-4-argon")
        self.assertEqual((gemini.status, gemini.match), ("official", "alias"))
        self.assertEqual(gemini.billing_model, "gemini-4-carbon")
        permissive = PriceBook(
            self.store.entries(),
            resolver=ChannelResolver(self.config, load_sources()),
            require_official_channel=False,
        )
        relay = permissive.resolve("deepseek-v4.1-flash", "opencode-go/deepseek-v4.1-flash")
        self.assertEqual((relay.status, relay.match), ("official", "alias"))
        relay_gemini = permissive.resolve("gemini-4-argon", "startoken/gemini-4-argon")
        self.assertEqual((relay_gemini.status, relay_gemini.match), ("official", "alias"))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = write_config(self.tmp)
        self.store = make_store()
        self.db = str(Path(self.tmp) / "data_v4.db")
        self._build_db()

    def _build_db(self) -> None:
        con = sqlite3.connect(self.db)
        con.execute(
            """
            CREATE TABLE chat_request_stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT,
                provider_id TEXT,
                provider_model TEXT,
                status TEXT,
                token_input_other INTEGER,
                token_input_cached INTEGER,
                token_output INTEGER,
                duration REAL,
                plugin_id TEXT,
                conversation_id TEXT,
                umo TEXT
            )
            """
        )
        rows = [
            # 2026-12-24 周四 02:00 UTC = 10:00 东八区 → DeepSeek 峰时
            ("2026-12-24 02:00:00", "deepseek/deepseek-flash", "deepseek-flash", "completed", 1000, 9000, 500, 2.4, "", "c1", "aiocqhttp:FriendMessage:1"),
            # 2026-12-26 周六 02:00 UTC → 谷时
            ("2026-12-26 02:00:00", "deepseek/deepseek-flash", "deepseek-flash", "completed", 2000, 0, 1000, 4.4, "", "c1", "aiocqhttp:FriendMessage:1"),
            # 第三方中转：有官方参考价但不自动计价
            ("2026-12-25 03:00:00", "relay/kimi-k3", "kimi-k3", "completed", 500, 0, 200, 1.0, "", "c2", "aiocqhttp:GroupMessage:2"),
            # 失败请求
            ("2026-12-25 04:00:00", "deepseek/deepseek-flash", "deepseek-flash", "failed", 0, 0, 0, 0.3, "", "c1", "aiocqhttp:FriendMessage:1"),
            # 没有模型名
            ("2026-12-25 05:00:00", "deepseek/deepseek-flash", "", "completed", 100, 0, 10, 0.2, "", "c1", "aiocqhttp:FriendMessage:1"),
            # Google 官方
            ("2026-12-25 06:00:00", "google/gemini-3.8-flash", "gemini-3.8-flash", "completed", 3000, 4000, 2000, 3.0, "astrbot_plugin_demo", "c3", "aiocqhttp:FriendMessage:3"),
        ]
        con.executemany(
            "INSERT INTO chat_request_stats (created_at, provider_id, provider_model, status, token_input_other, token_input_cached, token_output, duration, plugin_id, conversation_id, umo) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        con.commit()
        con.close()

    def make_ledger(self, **kwargs):
        book = make_book(self.store, self.config, **kwargs)
        return Ledger(self.db, book, basis="official")

    def test_compare_groups_by_model_and_channel(self):
        payload = self.make_ledger().compare(date(2026, 12, 21), date(2026, 12, 27))
        rows = {(r["provider_id"], r["model"]): r for r in payload["rows"]}
        self.assertEqual(set(rows), {
            ("deepseek/deepseek-flash", "deepseek-flash"),
            ("relay/kimi-k3", "kimi-k3"),
            ("deepseek/deepseek-flash", ""),
            ("google/gemini-3.8-flash", "gemini-3.8-flash"),
        })
        deepseek = rows[("deepseek/deepseek-flash", "deepseek-flash")]
        self.assertEqual(deepseek["requests"], 3)
        self.assertEqual(deepseek["fail"], 1)
        self.assertEqual(deepseek["miss"], 3000)
        self.assertEqual(deepseek["hit"], 9000)
        self.assertEqual(deepseek["cache_rate"], 75.0)
        self.assertEqual(deepseek["price_status"], "official")
        self.assertIn("USD", deepseek["costs"])
        self.assertGreater(deepseek["costs"]["USD"], 0)

        third_party = rows[("relay/kimi-k3", "kimi-k3")]
        self.assertEqual(third_party["price_status"], "unpriced")
        self.assertEqual(third_party["registry"], "third_party_reference")
        self.assertEqual(third_party["costs"], {})

        unknown = rows[("deepseek/deepseek-flash", "")]
        self.assertEqual(unknown["price_status"], "unidentified")

    def test_unpriced_requests_excluded_from_total(self):
        payload = self.make_ledger().compare(date(2026, 12, 21), date(2026, 12, 27))
        rows = payload["rows"]
        total = sum(r["costs"].get("USD", 0) for r in rows)
        self.assertGreater(total, 0)
        # 未计价的两行没有贡献费用
        self.assertEqual(payload["totals_by_currency"].get("USD", 0), pytest_approx(total))

    def test_overview_coverage_and_periods(self):
        overview = self.make_ledger().overview(date(2026, 12, 21), date(2026, 12, 27))
        totals = overview["totals"]
        self.assertEqual(totals["requests"], 6)
        self.assertEqual(totals["fail"], 1)
        self.assertEqual(totals["unpriced_requests"], 2)
        self.assertEqual(totals["unidentified_requests"], 1)
        self.assertEqual(totals["models"], 4)
        self.assertEqual(totals["priced_models"], 2)
        self.assertEqual(totals["unpriced_models"], 2)
        # 6 次里识别到模型的有 5 次（relay 的 kimi-k3 算「第三方参考」也算识别到）
        self.assertEqual(totals["identified"], 5)
        self.assertAlmostEqual(totals["identification_coverage"], round(5 / 6 * 100, 1), places=1)
        self.assertAlmostEqual(totals["auto_pricing_coverage"], round(4 / 5 * 100, 1), places=1)
        for key in ("today", "week", "month", "all"):
            self.assertIn(key, overview["periods"])

    def test_detail_pagination(self):
        payload = self.make_ledger().detail("deepseek/deepseek-flash", "deepseek-flash", date(2026, 12, 21), date(2026, 12, 27), limit=2)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(len(payload["rows"]), 2)
        first = payload["rows"][0]
        self.assertIn("cost", first)
        self.assertIn("tier", first)
        self.assertEqual(first["at"], "2026-12-26 10:00:00")

    def test_trend_series_and_registry(self):
        ledger = self.make_ledger()
        trend = ledger.trend(date(2026, 12, 21), date(2026, 12, 27))
        self.assertEqual(len(trend["days"]), 7)
        day = next(d for d in trend["days"] if d["date"] == "2026-12-24")
        self.assertEqual(day["requests"], 1)
        self.assertGreater(day["currencies"]["USD"]["total"], 0)
        registry = ledger.registry()
        kinds = {(row["provider_id"], row["model"]): row["registry"] for row in registry["rows"]}
        self.assertEqual(kinds[("relay/kimi-k3", "kimi-k3")], "third_party_reference")
        self.assertEqual(kinds[("deepseek/deepseek-flash", "deepseek-flash")], "matched_official")

    def test_unmatched_observed_feeds_pending_queue(self):
        observed = self.make_ledger().unmatched_observed()
        keys = {(item["model_raw"], item["provider_hint"]) for item in observed}
        self.assertIn(("kimi-k3", "relay/kimi-k3"), keys)
        self.assertNotIn(("deepseek-flash", "deepseek/deepseek-flash"), keys)

    def test_csv_export_has_bom_and_rows(self):
        compare = self.make_ledger().compare(date(2026, 12, 21), date(2026, 12, 27))
        text = compare_csv(compare)
        self.assertTrue(text.startswith("\ufeff"))
        self.assertIn("provider_id,model", text)
        self.assertIn("deepseek-flash", text)
        detail = self.make_ledger().detail("deepseek/deepseek-flash", "deepseek-flash", date(2026, 12, 21), date(2026, 12, 27))
        detail_text = detail_csv(detail)
        self.assertTrue(detail_text.startswith("\ufeff"))
        self.assertIn("source_url", detail_text)


class FetchCacheTests(unittest.TestCase):
    def test_only_applied_cache_skips_reparsing(self):
        import hashlib

        from pricing.sync import fetch_text, mark_cache_applied

        cache_dir = Path(tempfile.mkdtemp())
        url = "data:text/plain,hello"
        content = b"hello"
        cache_file = cache_dir / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")
        digest = hashlib.sha256(content).hexdigest()
        cache_file.write_text(
            json.dumps({"url": url, "hash": digest, "applied": True}), encoding="utf-8"
        )
        text, info = fetch_text(url, timeout=5, retries=0, cache_dir=cache_dir)
        self.assertIsNone(text)
        self.assertTrue(info.get("unchanged"))

        # 上一轮没有把结果落盘：即便哈希一致，也要拿回正文重新解析
        cache_file.write_text(
            json.dumps({"url": url, "hash": digest, "applied": False}), encoding="utf-8"
        )
        text, info = fetch_text(url, timeout=5, retries=0, cache_dir=cache_dir)
        self.assertEqual(text, "hello")
        self.assertFalse(info.get("unchanged"))
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        self.assertFalse(data.get("applied"))

        mark_cache_applied(url, cache_dir)
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        self.assertTrue(data.get("applied"))


class WebViewEmbeddingTests(unittest.TestCase):
    def test_model_ledger_is_shadow_dom_tab_inside_context_view(self):
        metadata = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
        self.assertIn("name: context", metadata)
        self.assertNotIn("name: model_ledger", metadata)
        self.assertFalse((ROOT / "views" / "model_ledger").exists())
        self.assertFalse((ROOT / "views" / "context" / "model_ledger.html").exists())
        index = (ROOT / "views" / "context" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="tab-model-btn"', index)
        self.assertIn('id="model-ledger-root"', index)
        self.assertIn('id="model-ledger-template"', index)
        self.assertIn('id="compare-table"', index)
        self.assertNotIn("model-ledger-frame", index)
        bridge_pos = index.find("/api/plugin/page/bridge-sdk.js")
        ledger_pos = index.find("./model_ledger.js")
        app_pos = index.find("./app.js")
        self.assertGreaterEqual(bridge_pos, 0)
        self.assertLess(bridge_pos, ledger_pos)
        self.assertLess(bridge_pos, app_pos)
        app = (ROOT / "views" / "context" / "app.js").read_text(encoding="utf-8")
        self.assertIn('switchTab("model")', app)
        self.assertNotIn("loadModelFrame", app)
        self.assertNotIn("ctx-view:model-ledger-height", app)
        embedded_js = (ROOT / "views" / "context" / "model_ledger.js").read_text(encoding="utf-8")
        self.assertIn('attachShadow({ mode: "open" })', embedded_js)
        self.assertIn("modelLedgerTemplate.content.cloneNode(true)", embedded_js)
        self.assertIn("modelLedgerRoot.querySelectorAll", embedded_js)
        self.assertNotIn("window.parent.AstrBotPluginView", embedded_js)
        embedded_css = (ROOT / "views" / "context" / "model_ledger.css").read_text(encoding="utf-8")
        self.assertIn(":host {", embedded_css)
        self.assertNotIn("html.model-ledger-embed", embedded_css)


def pytest_approx(value):
    """小比较器，不依赖 pytest。"""
    expected = float(value)

    class _Approx:
        def __eq__(self, other):
            return abs(float(other) - expected) < 1e-6

    return _Approx()


if __name__ == "__main__":
    unittest.main()
