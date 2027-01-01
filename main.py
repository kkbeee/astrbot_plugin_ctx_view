"""看上下文：在聊天或面板里看会话的上下文大小、缓存命中与花费。

原来靠 看上下文.bat 调 tools/ctx_now.py 读 data_v4.db 的 conversations 表；
AstrBot 4.30 把会话改成事件溯源存储（conversations_v3 + conversation_events），
旧脚本就报 no such table。这个插件按新结构读，提供聊天命令，
并在面板侧栏「扩展功能 → 大肥鱼账本」里提供一个图形页面。

1.2.0 起在 ctx_core 的「当前会话」之外加了 ctx_stats 统计层：
今日/本周/本月/累计、按天趋势、模型与渠道拆分、预算、峰谷折扣。
1.3.0 起默认为「官方 API 口径」：按官方峰谷价算，跟官方账单对得上；
1.3.1 把峰谷边界改成官方规则（工作日 09:00–12:00、14:00–18:00 原价，其余五折）；
1.3.2 修单次请求的花费：表格每一行和「这一次」也按请求发生的时刻打折，
        之前只有汇总套了谷时折扣，逐条明细还是原价。
1.3.3 版本号对齐发布：代码与 1.3.2 一致，用于插件市场按新版本重新拉取打包。
1.3.4 适配 AstrBot 4.30.2：每次请求明细从 provider_stats 迁到 chat_request_stats，
        读取时两张表按时间合并，历史账本和新请求都还在（页面不再停在升级前）。
1.4.0 口径与细节修复 + 面板视觉升级：
        - 本周花费改为自然周（周一至今）而非滚动近 7 天；
        - 失败/中断的 0-token 请求不再把会话当前上下文覆盖清零；
        - 会话页与聊天命令单条花费同步支持 model_prices 按模型单价覆盖；
        - 峰谷徽标与预算条解耦（未配预算也常驻显示），修复峰谷色彩语义与默认口径同步；
        - 新增调用来源（主对话 / 各插件）统计，重构面板样式、交互式趋势图与时段图。
1.5.0 多模型账本（原「模型账本」方案的第一版）：
        - 每个模型独立计价；未配置价格的模型显示「待计价」，不再静默按 DeepSeek 价；
        - 渠道识别：只有官方 API（主机名命中官方来源）才自动套官方价，第三方中转只给参考价；
        - 内置官方价格快照 + 每日同步（DeepSeek / Kimi / 智谱 / Google 适配器），
          新模型自动补价，已用模型的调价默认进「待确认」，手工价锁定不被覆盖；
        - 新面板「模型账本」：模型对比、费用趋势、单模型下钻、价格中心；
        - 新命令：/模型账本、/模型价格、/模型未计价、/模型识别。
        - 旧的 /上下文、/上下文统计 与「大肥鱼账本」页保持原样（历史口径），方便对账。
1.5.3 峰谷计价的法定节假日表自动维护：内置 2024–2027 年国务院放假安排快照，
        后台每日从 holiday-cn（抓国务院公告）同步当年与次年，失败时回退内置快照；
        调休上班日只归旧峰谷规则，DeepSeek 官方口径仍按周一至周五（不含法定节假日），
        手工 peak_holidays / peak_workdays 仍会叠加覆盖。
网页统计页与会话页均可在官方口径 / 原价口径之间即时切换。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import error_response, json_response, request, stream_response

try:  # 同目录的核心逻辑（插件以包的方式加载）
    from . import ctx_core, ctx_stats, model_registry, model_stats, price_book
    from .pricing import catalog as pricing_catalog
    from .pricing import cn_holidays
    from .pricing import matcher as pricing_matcher
    from .pricing import schema as pricing_schema
    from .pricing import sync as pricing_sync
except ImportError:  # pragma: no cover - 兜底，兼容个别加载方式
    import ctx_core  # type: ignore[no-redef]
    import ctx_stats  # type: ignore[no-redef]
    import model_registry  # type: ignore[no-redef]
    import model_stats  # type: ignore[no-redef]
    import price_book  # type: ignore[no-redef]
    from pricing import catalog as pricing_catalog  # type: ignore[no-redef]
    from pricing import cn_holidays  # type: ignore[no-redef]
    from pricing import matcher as pricing_matcher  # type: ignore[no-redef]
    from pricing import schema as pricing_schema  # type: ignore[no-redef]
    from pricing import sync as pricing_sync  # type: ignore[no-redef]

PLUGIN_NAME = "astrbot_plugin_ctx_view"
PLUGIN_VERSION = "1.5.3"

_CURRENCY_SYMBOL = {"CNY": "¥", "USD": "$", "EUR": "€", "JPY": "JP¥", "HKD": "HK$", "GBP": "£"}
_PRICE_STATUS_LABEL = {
    "manual": "手工价",
    "official": "官方价",
    "default": "默认价估算",
    "unpriced": "待计价",
    "unidentified": "未识别",
}
_REGISTRY_LABEL = {
    "matched_official": "官方匹配",
    "matched_alias": "官方别名匹配",
    "needs_review": "待确认渠道",
    "third_party_reference": "第三方参考价",
    "no_public_price": "无公开官方价",
    "ambiguous_model": "模型歧义",
    "sync_stale": "价格可能过期",
    "manual": "手工价",
    "default": "默认价",
    "unidentified": "未识别",
}


def _money(amount: object, currency: str = "CNY") -> str:
    try:
        value = float(amount)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "—"
    symbol = _CURRENCY_SYMBOL.get(str(currency or "CNY").upper(), f"{currency} ")
    if value <= 0:
        return f"{symbol}0"
    if value < 0.01:
        return f"{symbol}{value:.4f}"
    if value < 1:
        return f"{symbol}{value:.3f}".rstrip("0").rstrip(".")
    return f"{symbol}{value:.2f}"


def _price_label(row: dict) -> str:
    status = str(row.get("price_status") or "")
    label = _PRICE_STATUS_LABEL.get(status, status or "—")
    registry = str(row.get("registry") or "")
    extra = _REGISTRY_LABEL.get(registry, "")
    if status in ("unpriced", "unidentified") and extra:
        label = f"{label}（{extra}）"
    if row.get("locked"):
        label += "·锁定"
    if row.get("stale"):
        label += "·可能过期"
    return label


@register(
    PLUGIN_NAME,
    "dsh",
    "看会话的上下文大小、缓存命中率与花费（聊天命令 + 面板侧栏页面，适配 AstrBot 4.30 事件溯源存储）",
    PLUGIN_VERSION,
)
class CtxViewPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context, config)
        self.config: dict = dict(config or {})
        self._db_path = self._cfg_str("db_path", "") or ctx_core.find_db()
        if self._db_path:
            logger.info(f"[ctx_view] 已加载，数据库：{self._db_path}")
        else:
            logger.warning("[ctx_view] 没找到 data_v4.db，请在插件配置里手填 db_path")
        try:
            context.register_web_api(
                f"/{PLUGIN_NAME}/overview",
                self.page_overview,
                ["GET"],
                "读取会话上下文用量（看上下文网页视图）",
            )
            context.register_web_api(
                f"/{PLUGIN_NAME}/stats",
                self.page_stats,
                ["GET"],
                "读取费用统计（按天/模型/渠道/小时，看上下文网页视图）",
            )
        except Exception:  # noqa: BLE001 - 老版本没有 Web API 时不影响聊天命令
            logger.exception("[ctx_view] 注册网页视图接口失败，网页视图将不可用")
        self._setup_model_ledger()
        try:
            self._ensure_holiday_scheduler()
        except Exception:  # noqa: BLE001 - 后台任务起不来也不能影响加载
            logger.debug("[ctx_view] 节假日表同步未能在加载时启动", exc_info=True)

    # ------------------------------------------------------------------ 配置
    def _cfg(self, key: str, default):
        value = self.config.get(key, default)
        if value is None or value == "":
            return default
        return value

    def _cfg_str(self, key: str, default: str = "") -> str:
        return str(self._cfg(key, default)).strip()

    def _cfg_int(self, key: str, default: int) -> int:
        try:
            return int(self._cfg(key, default))
        except (TypeError, ValueError):
            return default

    def _cfg_float(self, key: str, default: float) -> float:
        try:
            return float(self._cfg(key, default))
        except (TypeError, ValueError):
            return default

    def _cfg_bool(self, key: str, default: bool) -> bool:
        value = self.config.get(key, default)
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return default
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def _cfg_optional_float(self, key: str) -> float | None:
        value = self.config.get(key)
        if value in (None, ""):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    def _config_list(self, key: str) -> list[str]:
        raw = self._cfg_str(key, "")
        return [
            part.strip()
            for part in raw.replace("，", ",").replace("\n", ",").split(",")
            if part.strip()
        ]

    def _prices(self) -> ctx_core.Prices:
        return ctx_core.Prices(
            miss=self._cfg_float("price_miss", 2.0) / 1_000_000,
            hit=self._cfg_float("price_hit", 0.04) / 1_000_000,
            out=self._cfg_float("price_out", 8.0) / 1_000_000,
        )

    def _book(self) -> ctx_stats.PriceBook:
        raw = self._cfg_str("model_prices", "")
        book = ctx_stats.parse_price_book(self._prices(), raw)
        if raw and not book.overrides:
            logger.warning("[ctx_view] model_prices 解析失败，按默认单价计算")
        return book

    def _holiday_store(self):
        store = getattr(self, "_cn_holiday_store", None)
        if store is None:
            store = cn_holidays.HolidayStore(self._data_dir())
            self._cn_holiday_store = store
        return store

    def _cn_auto_calendar(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """内置快照 + 同步文件（自动节假日表）；同步成功后清缓存。"""
        cache = getattr(self, "_cn_holiday_cache", None)
        if cache is None:
            data = self._holiday_store().load()
            cache = (
                tuple(sorted({day for entry in data.values() for day in entry.get("holidays") or []})),
                tuple(sorted({day for entry in data.values() for day in entry.get("workdays") or []})),
            )
            self._cn_holiday_cache = cache
        return cache

    def _holiday_lists(self) -> tuple[list[str], list[str]]:
        """峰谷计价用的（节假日，调休上班日）：自动表 + 手工配置。"""
        manual_holidays = self._config_list("peak_holidays")
        manual_workdays = self._config_list("peak_workdays")
        if not self._cfg_bool("cn_holidays_enabled", True):
            return manual_holidays, manual_workdays
        auto_holidays, auto_workdays = self._cn_auto_calendar()
        return (
            sorted(set(manual_holidays) | set(auto_holidays)),
            sorted(set(manual_workdays) | set(auto_workdays)),
        )

    def _offpeak(self) -> ctx_stats.OffPeak:
        holidays, workdays = self._holiday_lists()
        return ctx_stats.build_offpeak(
            enabled=bool(self._cfg("offpeak_enabled", True)),
            windows=self._cfg_str("peak_windows", ""),
            weekdays=self._cfg_str("peak_weekdays", ""),
            holidays=",".join(holidays),
            workdays=",".join(workdays),
            discount=self._cfg_float("offpeak_discount", 0.5),
        )

    def _basis(self) -> str:
        """默认计费口径：official = 官方 API 峰谷价；list = 原价上限。"""
        return ctx_stats.normalize_basis(self._cfg_str("billing_mode", "official"))

    def _request_basis(self) -> str:
        """网页可临时切口径（?basis=official|list），没带就按配置里的默认。"""
        try:
            raw = request.query.get("basis") or ""
        except Exception:  # noqa: BLE001 - 不在 web 请求里时退回配置
            raw = ""
        return ctx_stats.normalize_basis(raw or self._basis())

    def _factor(self, basis: str | None = None) -> ctx_core.Factor | None:
        """按计费口径给单次请求一个折扣系数；原价口径（list）不打折。"""
        if ctx_stats.normalize_basis(basis or self._basis()) == "list":
            return None
        return self._offpeak().factor

    def _stats_days(self, value: object = None) -> int:
        try:
            days = int(value if value is not None else self._cfg("stats_days", 14))
        except (TypeError, ValueError):
            days = 14
        return max(1, min(days, 90))

    def _budgets(self) -> tuple[float, float]:
        return (
            self._cfg_float("daily_budget", 0.0),
            self._cfg_float("monthly_budget", 0.0),
        )

    def _resolve_db(self) -> str:
        if self._db_path:
            return self._db_path
        self._db_path = self._cfg_str("db_path", "") or ctx_core.find_db()
        return self._db_path

    def _options(self, mode: str) -> dict:
        return {
            "mode": mode,
            "prices": self._prices(),
            "price_for": self._book().for_model,
            "factor": self._factor(),
            "max_ctx": self._cfg_int("max_context_tokens", 1_000_000),
            "recent": self._cfg_int("recent_count", 3),
            "limit": self._cfg_int("all_limit", 15),
            "show_model": bool(self._cfg("show_model", False)),
        }

    # ------------------------------------------------------------------ 取数
    async def _current_cid(self, event: AstrMessageEvent, umo: str) -> str | None:
        try:
            manager = self.context.conversation_manager
            return await manager.get_curr_conversation_id(umo)
        except Exception as exc:  # noqa: BLE001 - 接口变更时退回 umo 匹配
            logger.debug(f"[ctx_view] 读取当前会话 id 失败：{exc}")
            return None

    async def _summary(
        self,
        days: int | None = None,
        basis: str | None = None,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict:
        daily, monthly = self._budgets()
        return await asyncio.to_thread(
            ctx_stats.compute,
            self._resolve_db(),
            days=days or self._stats_days(),
            start_date=start_date,
            end_date=end_date,
            prices=self._prices(),
            book=self._book(),
            off=self._offpeak(),
            basis=basis or self._basis(),
            daily_budget=daily,
            monthly_budget=monthly,
        )

    async def _report(self, event: AstrMessageEvent, mode: str, days: int | None = None) -> str:
        db_path = self._resolve_db()
        if not db_path:
            return "找不到 data_v4.db。请在 AstrBot 面板的插件配置里填写 db_path。"
        umo = getattr(event, "unified_msg_origin", "") or ""
        cid = await self._current_cid(event, umo)
        try:
            if mode == "stats":
                span = self._stats_days(days)
                data = await self._summary(span)
                return ctx_stats.render_stats(data, span)
            report = await asyncio.to_thread(
                ctx_core.build_report,
                db_path,
                cid,
                umo,
                current_cid=cid,
                **self._options(mode),
            )
            if mode == "current":
                summary = await self._summary(1)
                report = f"{report}\n\n{ctx_stats.render_brief(summary)}"
            return report
        except FileNotFoundError:
            return f"数据库不见了：{db_path}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 生成上下文报告失败")
            return f"读上下文失败：{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------ 网页视图
    async def page_overview(self):
        """网页视图数据：全局概览 + 会话列表 + 选中会话的最近请求明细。"""
        self._ensure_holiday_scheduler()
        db_path = self._resolve_db()
        if not db_path:
            return error_response(
                "没找到 data_v4.db，请在插件配置里填写 db_path。", status_code=503
            )
        cid = (request.query.get("cid") or "").strip() or None
        try:
            recent = int(request.query.get("recent", 10))
        except (TypeError, ValueError):
            recent = 10
        basis = self._request_basis()
        try:
            book = self._book()
            data = await asyncio.to_thread(
                ctx_core.collect,
                db_path,
                cid,
                None,
                prices=self._prices(),
                price_for=book.for_model,
                factor=self._factor(basis),
                max_ctx=self._cfg_int("max_context_tokens", 1_000_000),
                recent=max(1, min(recent, 50)),
                limit=500,
            )
            summary = await self._summary(basis=basis)
        except FileNotFoundError:
            return error_response(f"数据库不见了：{db_path}", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取网页视图数据失败")
            return error_response(
                f"读取失败：{type(exc).__name__}: {exc}", status_code=500
            )

        totals = summary.get("sessions") or {}
        for item in data.get("sessions") or []:
            item.update(totals.get(item.get("cid"), {}))
        if data.get("selected"):
            data["selected"].update(totals.get(data["selected"].get("cid"), {}))
        data["summary"] = {
            key: summary[key]
            for key in ("now", "days", "basis", "basis_label", "peak", "budget", "all", "today", "week", "month", "latency")
            if key in summary
        }
        return json_response(data)

    async def page_stats(self):
        """统计视图数据：按天/自定义日期范围趋势、模型/渠道/来源/小时拆分、失败请求。"""
        self._ensure_holiday_scheduler()
        db_path = self._resolve_db()
        if not db_path:
            return error_response(
                "没找到 data_v4.db，请在插件配置里填写 db_path。", status_code=503
            )
        start = (request.query.get("start") or "").strip() or None
        end = (request.query.get("end") or "").strip() or None
        raw_days = request.query.get("days")
        days = self._stats_days(raw_days if raw_days is not None else 1)
        try:
            data = await self._summary(
                days,
                basis=self._request_basis(),
                start_date=start,
                end_date=end,
            )
        except FileNotFoundError:
            return error_response(f"数据库不见了：{db_path}", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取统计视图数据失败")
            return error_response(
                f"读取失败：{type(exc).__name__}: {exc}", status_code=500
            )
        return json_response(data)

    # ------------------------------------------------------------------ 命令
    @filter.command("上下文", alias={"看上下文", "ctx", "上下文长度"}, desc="看看当前会话的上下文有多大、花了多少钱")
    async def cmd_ctx(self, event: AstrMessageEvent):
        """当前会话：消息条数、上下文 token、缓存命中率、这一次的花费。"""
        yield event.plain_result(await self._report(event, "current"))
        event.stop_event()

    @filter.command("上下文今日", alias={"ctx今日"}, desc="今天一共花了多少钱、几个请求")
    async def cmd_ctx_today(self, event: AstrMessageEvent):
        """今天的汇总 + 当前会话的这一次。"""
        yield event.plain_result(await self._report(event, "stats", 1))
        event.stop_event()

    @filter.command("上下文统计", alias={"上下文花费", "ctxstats"}, desc="最近几天的花费、命中率与模型分布")
    async def cmd_ctx_stats(self, event: AstrMessageEvent):
        """最近 stats_days 天（默认 14）的汇总。"""
        yield event.plain_result(await self._report(event, "stats"))
        event.stop_event()

    @filter.command("上下文全部", alias={"全部上下文", "所有上下文", "ctxall"}, desc="列出所有会话的上下文大小与花费")
    async def cmd_ctx_all(self, event: AstrMessageEvent):
        """所有会话按最近活动排序。"""
        yield event.plain_result(await self._report(event, "all"))
        event.stop_event()

    @filter.command("上下文帮助", alias={"ctxhelp"}, desc="看上下文的用法说明")
    async def cmd_ctx_help(self, event: AstrMessageEvent):
        """用法说明。"""
        yield event.plain_result(ctx_core.render_help())
        event.stop_event()

    # ------------------------------------------------------------------ 模型账本命令
    @staticmethod
    def _cmd_args(event: AstrMessageEvent, command: str = "") -> str:
        """取命令后面的参数；不认识前缀时原样返回。"""
        text = (getattr(event, "message_str", "") or "").strip().lstrip("/").strip()
        if command and text.startswith(command):
            return text[len(command) :].strip()
        parts = text.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ""

    @filter.command("模型账本", alias={"model_ledger", "ledger"}, desc="按模型看请求量、token、缓存命中、费用与单价")
    async def cmd_model_ledger(self, event: AstrMessageEvent):
        """/模型账本 [今日|本周|近7天|近30天|本月|累计|<模型名>]"""
        await self._ensure_ledger_scheduler()
        args = self._cmd_args(event, "模型账本")
        try:
            text = await asyncio.to_thread(self._model_ledger_report, args)
        except FileNotFoundError:
            text = "找不到 data_v4.db。请在 AstrBot 面板的插件配置里填写 db_path。"
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 生成模型账本失败")
            text = f"读模型账本失败：{type(exc).__name__}: {exc}"
        yield event.plain_result(text)
        event.stop_event()

    @filter.command("模型价格", alias={"model_price", "modelprice"}, desc="看官方价格目录状态，或 同步/待确认/节假日")
    async def cmd_model_price(self, event: AstrMessageEvent):
        """/模型价格 [同步|待确认|节假日]"""
        await self._ensure_ledger_scheduler()
        args = self._cmd_args(event, "模型价格")
        if args.startswith("节假日"):
            if "同步" in args or "更新" in args:
                self._track_task(asyncio.create_task(self._run_holiday_sync()))
                text = "已开始同步中国法定节假日表（国务院公告口径），完成后可再发 /模型价格 节假日 查看。"
            else:
                text = self._render_holiday_status()
        elif args.startswith("同步"):
            self._track_task(asyncio.create_task(self._run_ledger_sync(manual=True)))
            self._track_task(asyncio.create_task(self._run_holiday_sync()))
            text = "已开始检查官方价格与节假日表，完成后可在「模型账本 → 价格中心」或 /模型价格 查看结果。"
        elif args.startswith("待确认"):
            text = self._render_candidates(self._store().candidates())
        else:
            text = self._render_price_status()
        yield event.plain_result(text)
        event.stop_event()

    @filter.command("模型未计价", alias={"model_unpriced"}, desc="列出还没计价的模型与原因")
    async def cmd_model_unpriced(self, event: AstrMessageEvent):
        """没匹配到价格（或渠道待确认）的模型。"""
        await self._ensure_ledger_scheduler()
        try:
            text = await asyncio.to_thread(self._render_unpriced)
        except FileNotFoundError:
            text = "找不到 data_v4.db。请在 AstrBot 面板的插件配置里填写 db_path。"
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 列出未计价模型失败")
            text = f"读取失败：{type(exc).__name__}: {exc}"
        yield event.plain_result(text)
        event.stop_event()

    @filter.command("模型识别", alias={"model_registry"}, desc="看模型识别、渠道与官方价匹配情况")
    async def cmd_model_registry(self, event: AstrMessageEvent):
        """已出现模型的渠道、匹配状态与覆盖率。"""
        await self._ensure_ledger_scheduler()
        try:
            text = await asyncio.to_thread(self._render_registry)
        except FileNotFoundError:
            text = "找不到数据文件 data_v4.db，请在插件配置里填写 db_path。"
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 生成模型识别报告失败")
            text = f"读取失败：{type(exc).__name__}: {exc}"
        yield event.plain_result(text)
        event.stop_event()

    # ------------------------------------------------------------------ 模型账本公共
    def _setup_model_ledger(self) -> None:
        routes = [
            ("models/overview", self.api_models_overview, ["GET"], "模型账本总览"),
            ("models/compare", self.api_models_compare, ["GET"], "模型对比表"),
            ("models/trend", self.api_models_trend, ["GET"], "分模型费用趋势"),
            ("models/detail", self.api_models_detail, ["GET"], "单模型请求明细"),
            ("models/registry", self.api_models_registry, ["GET"], "模型识别与价格匹配状态"),
            ("models/export", self.api_models_export, ["GET"], "模型汇总/明细 CSV 导出"),
            ("prices/catalog", self.api_prices_catalog, ["GET"], "当前价格目录"),
            ("prices/candidates", self.api_prices_candidates, ["GET"], "待确认的价格变更"),
            ("prices/sources", self.api_prices_sources, ["GET"], "官方来源与同步状态"),
            ("prices/sync", self.api_prices_sync, ["POST"], "手动触发官方价格同步"),
            ("prices/apply", self.api_prices_apply, ["POST"], "应用候选价格"),
            ("prices/ignore", self.api_prices_ignore, ["POST"], "忽略候选价格"),
            ("prices/lock", self.api_prices_lock, ["POST"], "设置/锁定/清除手工价"),
            ("prices/import", self.api_prices_import, ["POST"], "导入手工价格快照"),
            ("prices/export", self.api_prices_export, ["GET"], "导出价格目录"),
            ("prices/rollback", self.api_prices_rollback, ["POST"], "回滚价格目录版本"),
        ]
        try:
            for route, handler, methods, desc in routes:
                self.context.register_web_api(f"/{PLUGIN_NAME}/{route}", handler, methods, desc)
        except Exception:  # noqa: BLE001
            logger.exception("[ctx_view] 注册模型账本接口失败，模型账本网页视图将不可用")

    def _data_dir(self) -> Path:
        try:
            from astrbot.core.star.star_tools import StarTools

            return Path(StarTools.get_data_dir(PLUGIN_NAME))
        except Exception:  # noqa: BLE001
            db = self._resolve_db()
            base = Path(db).parent if db else Path.cwd()
            return base / "plugin_data" / PLUGIN_NAME

    def _store(self) -> pricing_catalog.CatalogStore:
        store = getattr(self, "_ledger_store", None)
        if store is None:
            store = pricing_catalog.CatalogStore(
                self._data_dir(), keep_versions=self._cfg_int("catalog_history_keep", 10)
            )
            self._ledger_store = store
        return store

    def _sources(self) -> list[dict]:
        sources = getattr(self, "_ledger_sources", None)
        if sources is None:
            sources = pricing_catalog.load_sources()
            self._ledger_sources = sources
        return sources

    def _resolver(self) -> model_registry.ChannelResolver:
        db = self._resolve_db()
        config_path = Path(db).parent / "cmd_config.json" if db else None
        resolver = getattr(self, "_ledger_resolver", None)
        if resolver is None or resolver.config_path != config_path:
            resolver = model_registry.ChannelResolver(config_path, self._sources())
            self._ledger_resolver = resolver
        return resolver

    def _legacy_default_prices(self) -> dict:
        return {
            "input_miss": {"standard": self._cfg_float("price_miss", 2.0)},
            "input_hit": {"standard": self._cfg_float("price_hit", 0.04)},
            "output": {"standard": self._cfg_float("price_out", 8.0)},
        }

    def _config_manual_items(self) -> list[dict]:
        raw = self._cfg_str("model_prices", "")
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except ValueError:
            logger.warning("[ctx_view] model_prices 不是合法 JSON，已忽略")
            return []
        if not isinstance(parsed, dict):
            return []
        return price_book.legacy_manual_items(parsed)

    def _manual_items(self, store: pricing_catalog.CatalogStore) -> list[dict]:
        items: list[dict] = []
        seen: set[str] = set()
        for item in store.manual_items():
            key = str(item.get("id") or "")
            if key and key not in seen:
                items.append(item)
                seen.add(key)
        for item in self._config_manual_items():
            key = str(item.get("id") or "")
            if key and key not in seen:
                items.append(item)
                seen.add(key)
        return items

    def _ledger_book(self) -> price_book.PriceBook:
        store = self._store()
        # 调休上班日不传给官方规则：DeepSeek 周末（含补班）一律按谷价。
        holidays, _ = self._holiday_lists()
        return price_book.PriceBook(
            store.entries(),
            manual_items=self._manual_items(store),
            default_prices=self._legacy_default_prices(),
            allow_default=self._cfg_bool("allow_default_price_for_unknown", False),
            legacy_factor=self._offpeak().factor,
            holidays=holidays,
            display_currency=self._cfg_str("display_currency", "CNY") or "CNY",
            usd_cny_rate=self._cfg_optional_float("usd_cny_rate"),
            require_official_channel=not self._cfg_bool(
                "official_price_allow_unverified_channel", False
            ),
            sync_statuses=store.sync_status().get("sources"),
            resolver=self._resolver(),
        )

    def _ledger(self, basis: str | None = None) -> model_stats.Ledger:
        return model_stats.Ledger(
            self._resolve_db(), self._ledger_book(), basis=basis or self._request_basis()
        )

    def _catalog_summary(self) -> dict:
        store = self._store()
        summary = store.status_summary()
        sync_status = store.sync_status()
        summary["last_sync_at"] = sync_status.get("last_run_at")
        summary["sync_sources"] = {
            provider: {
                "ok": item.get("ok"),
                "last_success_at": item.get("last_success_at"),
                "last_checked_at": item.get("last_checked_at"),
                "last_error": item.get("last_error"),
                "paused": item.get("paused"),
            }
            for provider, item in (sync_status.get("sources") or {}).items()
        }
        return summary

    def _stats_range(self, today: date | None = None) -> tuple[date, date]:
        now = today or datetime.now().date()
        return now - timedelta(days=self._stats_days() - 1), now

    def _range_from_query(self) -> tuple[date | None, date | None]:
        start = model_stats.parse_date(request.query.get("start"))
        end = model_stats.parse_date(request.query.get("end"))
        if start is None and end is None:
            raw_days = request.query.get("days")
            days = self._stats_days(raw_days if raw_days not in (None, "") else None)
            today = datetime.now().date()
            start = today - timedelta(days=days - 1)
            end = today
        return start, end

    def _update_pending(self, ledger: model_stats.Ledger) -> None:
        try:
            store = self._store()
            observed = ledger.unmatched_observed()
            pricing_sync.sync_pending_models(
                store, observed, pricing_matcher.CatalogIndex(store.entries())
            )
        except Exception:  # noqa: BLE001 - 补价队列失败不影响主流程
            logger.debug("[ctx_view] 更新补价队列失败", exc_info=True)

    # ------------------------------------------------------------------ 后台同步
    async def _ensure_ledger_scheduler(self) -> None:
        self._ensure_holiday_scheduler()
        if getattr(self, "_ledger_sync_lock", None) is None:
            self._ledger_sync_lock = asyncio.Lock()
        task = getattr(self, "_ledger_task", None)
        if task is None or task.done():
            self._ledger_task = asyncio.create_task(self._ledger_sync_loop())

    def _track_task(self, task: asyncio.Task) -> None:
        tasks = getattr(self, "_ledger_tasks", None)
        if tasks is None:
            tasks = self._ledger_tasks = set()
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _ledger_sync_loop(self) -> None:
        try:
            if self._cfg_bool("official_price_sync_enabled", True) and self._cfg_bool(
                "official_price_sync_on_startup", True
            ):
                await asyncio.sleep(20)
                await self._run_ledger_sync(manual=False)
            interval = max(1, self._cfg_int("official_price_sync_interval_hours", 24))
            while True:
                await asyncio.sleep(interval * 3600)
                if self._cfg_bool("official_price_sync_enabled", True):
                    await self._run_ledger_sync(manual=False)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("[ctx_view] 官方价格同步循环异常退出")

    def _ensure_holiday_scheduler(self) -> None:
        """启动节假日表同步循环；没有运行中的事件循环时等下一次调用。"""
        if not self._cfg_bool("cn_holidays_sync_enabled", True):
            return
        task = getattr(self, "_holiday_task", None)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._holiday_task = loop.create_task(self._holiday_sync_loop())

    async def _holiday_sync_loop(self) -> None:
        try:
            await asyncio.sleep(15)
            while True:
                if self._cfg_bool("cn_holidays_enabled", True):
                    await self._run_holiday_sync()
                await asyncio.sleep(24 * 3600)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("[ctx_view] 节假日表同步循环异常退出")

    async def _run_holiday_sync(self) -> dict:
        lock = getattr(self, "_holiday_lock", None)
        if lock is None:
            lock = self._holiday_lock = asyncio.Lock()
        if lock.locked():
            return {"ok": False, "running": True}
        async with lock:
            try:
                summary = await asyncio.to_thread(self._sync_holidays_blocking)
            except Exception as exc:  # noqa: BLE001
                logger.exception("[ctx_view] 节假日表同步失败")
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            logger.info(
                "[ctx_view] 节假日表同步完成：%s",
                json.dumps(summary.get("years"), ensure_ascii=False),
            )
            return summary

    def _sync_holidays_blocking(self) -> dict:
        today = datetime.now()
        summary = cn_holidays.sync(
            self._holiday_store(),
            [today.year, today.year + 1],
            timeout=max(3, self._cfg_int("official_price_sync_timeout_seconds", 15)),
            retries=max(0, self._cfg_int("price_sync_retries", 2)),
            template=self._cfg_str("cn_holidays_url_template", ""),
        )
        self._cn_holiday_cache = None
        return summary

    async def _run_ledger_sync(
        self, manual: bool = False, only: list[str] | None = None
    ) -> dict | None:
        lock = getattr(self, "_ledger_sync_lock", None)
        if lock is None:
            lock = self._ledger_sync_lock = asyncio.Lock()
        if lock.locked():
            return {"ok": False, "running": True}
        async with lock:
            try:
                summary = await asyncio.to_thread(self._sync_blocking, manual, only)
            except Exception as exc:  # noqa: BLE001
                logger.exception("[ctx_view] 官方价格同步失败")
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            logger.info(
                "[ctx_view] 官方价格同步完成：%s",
                json.dumps(
                    {key: value for key, value in summary.items() if key != "sources"},
                    ensure_ascii=False,
                ),
            )
            return summary

    def _sync_blocking(self, manual: bool, only: list[str] | None) -> dict:
        return pricing_sync.run_sync(
            self._store(),
            self._sources(),
            timeout=max(3, self._cfg_int("official_price_sync_timeout_seconds", 15)),
            retries=max(0, self._cfg_int("price_sync_retries", 2)),
            auto_fill_new_models=self._cfg_bool("official_price_auto_fill_new_models", True),
            auto_apply_updates=self._cfg_bool("official_price_auto_apply_updates", False),
            review_threshold=max(0.0, self._cfg_float("official_price_change_review_threshold", 0.1)),
            manual=manual,
            only=only,
        )

    # ------------------------------------------------------------------ 模型账本网页 API
    async def _json_body(self) -> dict:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return {}
        return body if isinstance(body, dict) else {}

    async def api_models_overview(self):
        await self._ensure_ledger_scheduler()
        db_path = self._resolve_db()
        if not db_path:
            return error_response("没找到 data_v4.db，请在插件配置里填写 db_path。", status_code=503)
        start, end = self._range_from_query()
        try:
            ledger = self._ledger()
            data = await asyncio.to_thread(
                ledger.overview, start, end, catalog=self._catalog_summary()
            )
            await asyncio.to_thread(self._update_pending, ledger)
        except FileNotFoundError:
            return error_response(f"数据库不见了：{db_path}", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取模型账本总览失败")
            return error_response(f"读取失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(data)

    async def api_models_compare(self):
        start, end = self._range_from_query()
        try:
            data = await asyncio.to_thread(self._ledger().compare, start, end)
        except FileNotFoundError:
            return error_response("找不到 data_v4.db。", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取模型对比失败")
            return error_response(f"读取失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(data)

    async def api_models_trend(self):
        start, end = self._range_from_query()
        if start is None or end is None:
            start, end = self._stats_range()
        try:
            data = await asyncio.to_thread(self._ledger().trend, start, end)
        except FileNotFoundError:
            return error_response("找不到 data_v4.db。", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取模型趋势失败")
            return error_response(f"读取失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(data)

    async def api_models_detail(self):
        provider_id = (request.query.get("provider_id") or "").strip()
        model = (request.query.get("model") or "").strip()
        if not model:
            return error_response("缺少 model 参数", status_code=400)
        try:
            limit = int(request.query.get("limit", 50))
            offset = int(request.query.get("offset", 0))
        except (TypeError, ValueError):
            limit, offset = 50, 0
        start, end = self._range_from_query()
        try:
            data = await asyncio.to_thread(
                self._ledger().detail,
                provider_id,
                model,
                start,
                end,
                limit=max(1, min(limit, 200)),
                offset=max(0, offset),
            )
        except FileNotFoundError:
            return error_response("找不到 data_v4.db。", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取模型明细失败")
            return error_response(f"读取失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(data)

    async def api_models_registry(self):
        await self._ensure_ledger_scheduler()
        start, end = self._range_from_query()
        try:
            ledger = self._ledger()
            data = await asyncio.to_thread(ledger.registry, start, end)
            await asyncio.to_thread(self._update_pending, ledger)
        except FileNotFoundError:
            return error_response("找不到 data_v4.db。", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 读取模型注册表失败")
            return error_response(f"读取失败：{type(exc).__name__}: {exc}", status_code=500)
        data["pending"] = self._store().pending_models()
        data["catalog"] = self._catalog_summary()
        return json_response(data)

    async def api_models_export(self):
        kind = (request.query.get("kind") or "compare").strip().lower()
        start, end = self._range_from_query()
        try:
            ledger = self._ledger()
            if kind == "detail":
                provider_id = (request.query.get("provider_id") or "").strip()
                model = (request.query.get("model") or "").strip()
                if not model:
                    return error_response("导出明细需要 model 参数", status_code=400)
                payload = await asyncio.to_thread(
                    ledger.detail, provider_id, model, start, end, limit=500, offset=0
                )
                text = model_stats.detail_csv(payload)
                filename = "model_ledger_detail.csv"
            else:
                payload = await asyncio.to_thread(ledger.compare, start, end)
                text = model_stats.compare_csv(payload)
                filename = "model_ledger_compare.csv"
        except FileNotFoundError:
            return error_response("找不到 data_v4.db。", status_code=404)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 导出模型账本失败")
            return error_response(f"导出失败：{type(exc).__name__}: {exc}", status_code=500)
        return stream_response(
            iter([text]),
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------ 价格中心 API
    async def api_prices_catalog(self):
        store = self._store()
        data = store.effective()
        return json_response(
            {
                "meta": self._catalog_summary(),
                "entries": data.get("entries") or [],
                "manual": store.manual_items(),
                "sync": store.sync_status(),
                "versions": store.versions(),
                "sources": self._sources(),
            }
        )

    async def api_prices_candidates(self):
        return json_response({"items": self._store().candidates()})

    async def api_prices_sources(self):
        store = self._store()
        status = store.sync_status()
        statuses = status.get("sources") or {}
        rows = []
        for source in self._sources():
            item = dict(source)
            item["status"] = statuses.get(str(source.get("provider") or ""), {})
            rows.append(item)
        return json_response(
            {
                "providers": rows,
                "last_run_at": status.get("last_run_at"),
                "last_result": status.get("last_result"),
                "pending": store.pending_models(),
            }
        )

    async def api_prices_sync(self):
        await self._ensure_ledger_scheduler()
        body = await self._json_body()
        only_raw = body.get("providers") or body.get("provider")
        only: list[str] | None = None
        if isinstance(only_raw, str) and only_raw.strip():
            only = [only_raw.strip()]
        elif isinstance(only_raw, list):
            only = [str(item).strip() for item in only_raw if str(item).strip()] or None
        lock = getattr(self, "_ledger_sync_lock", None)
        if lock is not None and lock.locked():
            return json_response({"started": False, "running": True})
        task = asyncio.create_task(self._run_ledger_sync(manual=True, only=only))
        self._track_task(task)
        return json_response({"started": True, "running": True})

    async def api_prices_apply(self):
        body = await self._json_body()
        try:
            candidate_id = int(body.get("id") or 0)
        except (TypeError, ValueError):
            candidate_id = 0
        if not candidate_id:
            return error_response("缺少候选编号 id", status_code=400)
        try:
            ok, message = await asyncio.to_thread(self._store().apply_candidate, candidate_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ctx_view] 应用候选价格失败")
            return error_response(f"应用失败：{type(exc).__name__}: {exc}", status_code=500)
        if not ok:
            return error_response(message or "应用失败", status_code=400)
        return json_response({"ok": True, "version": message, "meta": self._catalog_summary()})

    async def api_prices_ignore(self):
        body = await self._json_body()
        try:
            candidate_id = int(body.get("id") or 0)
        except (TypeError, ValueError):
            candidate_id = 0
        if not candidate_id:
            return error_response("缺少候选编号 id", status_code=400)
        ok, message = await asyncio.to_thread(self._store().ignore_candidate, candidate_id)
        if not ok:
            return error_response(message or "忽略失败", status_code=400)
        return json_response({"ok": True, "message": message})

    async def api_prices_lock(self):
        body = await self._json_body()
        store = self._store()
        action = str(body.get("action") or "set").strip().lower()
        key = str(body.get("key") or "").strip()
        if action == "clear":
            if not key:
                return error_response("缺少 key", status_code=400)
            await asyncio.to_thread(store.set_manual, key, None, event="clear_manual")
            return json_response({"ok": True, "manual": store.manual_items()})
        if action in ("lock", "unlock"):
            if not key:
                return error_response("缺少 key", status_code=400)
            item = await asyncio.to_thread(
                store.update_manual, key, locked=(action == "lock")
            )
            if item is None:
                return error_response(f"找不到手工价 {key}", status_code=404)
            return json_response({"ok": True, "item": item})
        model = str(body.get("model") or "").strip()
        if not model:
            return error_response("缺少 model", status_code=400)
        raw_prices = body.get("prices")
        try:
            prices = pricing_schema.normalize_prices(raw_prices)
        except pricing_schema.PriceSchemaError as exc:
            return error_response(f"价格不合法：{exc}", status_code=400)
        if "input_miss" not in prices or "output" not in prices:
            return error_response("至少要填写输入（未命中）与输出单价", status_code=400)
        provider_id = str(body.get("provider_id") or "").strip()
        model_key = pricing_matcher.normalize_model(model)
        if not key:
            key = f"{provider_id.lower()}|{model_key}" if provider_id else model_key
        item = {
            "model": model,
            "provider_id": provider_id,
            "currency": str(body.get("currency") or "CNY").upper(),
            "unit_tokens": pricing_schema.DEFAULT_UNIT_TOKENS,
            "prices": prices,
            "locked": bool(body.get("locked")),
            "source": "manual",
            "note": str(body.get("note") or "价格中心手工价"),
        }
        await asyncio.to_thread(store.set_manual, key, item, event="set_manual")
        stored = [i for i in store.manual_items() if i.get("id") == key]
        return json_response({"ok": True, "key": key, "item": stored[0] if stored else None})

    async def api_prices_import(self):
        body = await self._json_body()
        entries = body.get("entries")
        if not isinstance(entries, list) or not entries:
            return error_response("请提供 entries 数组（价格目录快照）", status_code=400)
        store = self._store()
        accepted: list[dict] = []
        rejected: list[str] = []
        for raw in entries:
            errors = pricing_schema.validate_entry(raw)
            if errors:
                rejected.append("; ".join(errors[:2]))
                continue
            try:
                entry = pricing_schema.normalize_entry(raw)
            except pricing_schema.PriceSchemaError as exc:
                rejected.append(str(exc))
                continue
            key = f"{entry['provider']}|{entry['model'].lower()}"
            accepted.append(
                {
                    "id": key,
                    "model": entry["model"],
                    "provider_id": "",
                    "vendor": entry["provider"],
                    "currency": entry["currency"],
                    "unit_tokens": entry["unit_tokens"],
                    "prices": entry["prices"],
                    "locked": False,
                    "source": "import",
                    "note": entry.get("note") or "用户导入的价格快照",
                    "source_url": entry.get("source_url") or "",
                    "updated_at": pricing_schema.now_iso(),
                }
            )
        if not accepted:
            return error_response("没有可导入的有效价格记录：" + "；".join(rejected[:3]), status_code=400)
        existing = {str(i.get("id") or ""): i for i in store.manual_items()}
        for item in accepted:
            existing[item["id"]] = item
        await asyncio.to_thread(store.save_manual_items, list(existing.values()))
        return json_response({"ok": True, "imported": len(accepted), "rejected": rejected[:10]})

    async def api_prices_export(self):
        store = self._store()
        data = store.effective()
        return json_response(
            {
                "meta": self._catalog_summary(),
                "entries": data.get("entries") or [],
                "manual": store.manual_items(),
            }
        )

    async def api_prices_rollback(self):
        body = await self._json_body()
        version = str(body.get("version") or "").strip()
        if not version:
            return error_response("缺少 version", status_code=400)
        ok, message = await asyncio.to_thread(self._store().rollback, version)
        if not ok:
            return error_response(message or "回滚失败", status_code=400)
        return json_response({"ok": True, "version": message, "meta": self._catalog_summary()})

    # ------------------------------------------------------------------ 命令行渲染
    def _command_range(self, text: str, today: date) -> tuple[date | None, date | None, str] | None:
        key = text.strip().lower()
        if key in ("", "今日", "今天", "today"):
            return today, today, "今日"
        if key in ("昨日", "昨天", "yesterday"):
            yesterday = today - timedelta(days=1)
            return yesterday, yesterday, "昨日"
        if key in ("本周", "week"):
            return today - timedelta(days=today.weekday()), today, "本周"
        if key in ("近7天", "7天", "7d", "近七天"):
            return today - timedelta(days=6), today, "近7天"
        if key in ("近30天", "30天", "30d", "近三十天"):
            return today - timedelta(days=29), today, "近30天"
        if key in ("本月", "month"):
            return today.replace(day=1), today, "本月"
        if key in ("累计", "全部", "all"):
            return None, None, "累计"
        return None

    def _model_ledger_report(self, args: str) -> str:
        db_path = self._resolve_db()
        if not db_path:
            return "找不到 data_v4.db。请在 AstrBot 面板的插件配置里填写 db_path。"
        ledger = self._ledger(self._basis())
        today = datetime.now().date()
        span = self._command_range(args, today)
        if span is None:
            return self._model_detail_text(ledger, args.strip(), today)
        start, end, label = span
        overview = ledger.overview(start, end)
        compare = ledger.compare(start, end)
        return self._render_model_summary(overview, compare, label)

    def _render_model_summary(self, overview: dict, compare: dict, label: str) -> str:
        totals = overview.get("totals") or {}
        costs = totals.get("costs") or {}
        if costs:
            priced_text = " / ".join(_money(amount, currency) for currency, amount in costs.items())
            display = totals.get("display")
            if display and (len(costs) > 1 or display.get("currency") not in costs):
                priced_text += f" ≈ {_money(display.get('amount'), display.get('currency'))}"
        else:
            priced_text = "¥0"
        lines = [
            f"【模型账本 · {label}】",
            f"已计价 {priced_text} · {totals.get('requests', 0)} 次请求 · {totals.get('models', 0)} 个模型",
            "",
        ]
        rows = compare.get("rows") or []
        for row in rows[:10]:
            if row.get("primary_cost") is not None:
                cost_text = _money(row["primary_cost"], row.get("primary_currency") or "")
            else:
                cost_text = "待计价"
            lines.append(
                f"{row.get('model') or '—':<20} {row.get('requests', 0):>4} 次  "
                f"{cost_text:>10}  命中 {row.get('cache_rate', 0)}%  {_price_label(row)}"
            )
        if not rows:
            lines.append("这个时间范围里没有请求记录。")
        unpriced = int(totals.get("unpriced_requests") or 0)
        unidentified = int(totals.get("unidentified_requests") or 0)
        if unpriced or unidentified:
            lines.append("")
            suffix = f"（其中未识别模型 {unidentified} 次）" if unidentified else ""
            lines.append(f"另有 {unpriced} 次请求未计价，未计入上面的费用{suffix}。")
        store = self._store()
        pending = len(store.pending_models())
        candidates = len(store.candidates())
        if pending or candidates:
            lines.append(f"补价队列 {pending} 个模型，待确认调价 {candidates} 条。")
        meta = store.status_summary()
        lines.append(
            f"价格目录：{meta.get('catalog_version')} · 同步于 {meta.get('generated_at') or '—'}"
        )
        lines.append("发「/模型账本 <模型名>」看单个模型，或打开面板「模型账本」看对比。")
        return "\n".join(lines)

    def _model_detail_text(
        self, ledger: model_stats.Ledger, query: str, today: date
    ) -> str:
        if not query:
            return "用法：/模型账本 [今日|本周|近7天|近30天|本月|累计|<模型名>]"
        needle = query.lower()
        registry = ledger.registry()
        matches = [
            row
            for row in registry.get("rows") or []
            if needle in str(row.get("model") or "").lower()
            or needle in str(row.get("billing_model") or "").lower()
        ]
        if not matches:
            entries = [
                entry
                for entry in self._store().entries()
                if needle in str(entry.get("model") or "").lower()
            ]
            if entries:
                lines = [f"【模型账本】目录里有 {len(entries)} 个匹配「{query}」的模型，但没有实际调用记录："]
                for entry in entries[:8]:
                    lines.append(
                        f"  {entry.get('provider')}:{entry.get('model')} · {entry.get('currency')} · {entry.get('display_name') or ''}"
                    )
                return "\n".join(lines)
            return f"没找到模型「{query}」（既没有调用记录，也不在官方目录里）。"
        row = matches[0]
        start, end = self._stats_range(today)
        detail = ledger.detail(row["provider_id"], row["model"], start, end, limit=5)
        channel = row.get("channel") or {}
        lines = [f"【模型账本 · {row.get('model')}】"]
        lines.append(f"渠道 {row.get('provider_id') or '—'}（{channel.get('note') or '渠道未知'}）")
        lines.append(
            f"匹配 {_REGISTRY_LABEL.get(str(row.get('registry')), row.get('registry') or '—')} · 价格 {_price_label(row)}"
        )
        window = f"近 {self._stats_days()} 天" if detail["total"] else f"近 {self._stats_days()} 天"
        lines.append(f"{window} {detail['total']} 次请求，最近 5 次：")
        for item in detail["rows"][:5]:
            if item.get("cost") is not None:
                cost_text = _money(item["cost"], item.get("currency") or "")
            else:
                cost_text = "待计价"
            lines.append(
                f"  {item.get('at')}  {item.get('miss')}+{item.get('hit')}→{item.get('out')}  {cost_text}  {item.get('status')}"
            )
        if not detail["rows"]:
            lines.append("  （这个时间范围里没有记录）")
        lines.append(f"价格来源：{row.get('source_url') or '—'}")
        return "\n".join(lines)

    def _render_holiday_status(self) -> str:
        store = self._holiday_store()
        data = store.load()
        status = store.status()
        synced = set(store.synced_years())
        lines = ["【中国法定节假日表】"]
        enabled = self._cfg_bool("cn_holidays_enabled", True)
        lines.append(f"自动表：{'已启用' if enabled else '已关闭'}（holiday-cn，每日抓取国务院公告）")
        for year in sorted(data):
            entry = data[year]
            source = "已同步" if year in synced else "内置"
            lines.append(
                f"  {year} · 放假 {len(entry.get('holidays') or [])} 天 · "
                f"调休上班 {len(entry.get('workdays') or [])} 天 · {source}"
            )
        if not data:
            lines.append("  暂无数据")
        lines.append(f"最近同步：{status.get('last_run_at') or '还没同步过'}")
        for year, item in sorted((status.get("years") or {}).items()):
            if item.get("status") == "unpublished":
                lines.append(f"  {year}：国务院还没发布这一年的安排")
            elif item.get("status") == "failed":
                first = (item.get("errors") or ["未知错误"])[0]
                lines.append(f"  {year} 同步失败：{str(first)[:120]}")
        lines.append(
            f"手工覆盖：peak_holidays {len(self._config_list('peak_holidays'))} 条 · "
            f"peak_workdays {len(self._config_list('peak_workdays'))} 条"
        )
        lines.append("用法：/模型价格 节假日 · /模型价格 节假日 同步")
        return "\n".join(lines)

    def _render_price_status(self) -> str:
        store = self._store()
        meta = store.status_summary()
        sync = store.sync_status()
        lines = ["【模型价格】"]
        lines.append(
            f"目录 {meta.get('catalog_version')}（内置 {meta.get('builtin_version')}）· "
            f"{meta.get('models_total')} 个模型 / {meta.get('providers_total')} 家厂商"
        )
        lines.append(
            f"待确认变更 {meta.get('candidates', 0)} 条 · 待补价模型 {meta.get('pending_models', 0)} 个"
        )
        lines.append(f"最近同步：{sync.get('last_run_at') or '还没同步过'}")
        for provider, item in (sync.get("sources") or {}).items():
            mark = "✓" if item.get("ok") else ("…" if item.get("ok") is None else "✗")
            extra = f" · {item.get('last_error')}" if item.get("last_error") else ""
            if item.get("paused"):
                extra += " · 已暂停自动同步"
            lines.append(f"  {mark} {provider} · {item.get('last_success_at') or '—'}{extra}")
        lines.append("用法：/模型价格 同步 · /模型价格 待确认")
        return "\n".join(lines)

    def _render_candidates(self, items: list[dict]) -> str:
        if not items:
            return "【模型价格】没有待确认的变更。"
        lines = [f"【模型价格 · 待确认 {len(items)} 条】"]
        for item in items[:10]:
            kind = "新模型" if item.get("kind") == "new_model" else "调价"
            flag = " ⚠ 变化较大" if item.get("large_change") else ""
            lines.append(
                f"#{item.get('id')} {kind} {item.get('provider')}:{item.get('model')}{flag}"
            )
            changes = item.get("changes") or []
            for change in changes[:4]:
                pct = change.get("pct")
                pct_text = f" ({pct:+.1f}%)" if isinstance(pct, (int, float)) else ""
                lines.append(
                    f"    {change.get('item')}.{change.get('tier')}: {change.get('old')} → {change.get('new')}{pct_text}"
                )
            if not changes:
                entry = item.get("new") or {}
                prices = entry.get("prices") or {}
                lines.append(f"    {entry.get('currency')} · 输入 {prices.get('input_miss')} · 输出 {prices.get('output')}")
        lines.append("在「模型账本 → 价格中心」应用或忽略。")
        return "\n".join(lines)

    def _render_unpriced(self) -> str:
        ledger = self._ledger(self._basis())
        registry = ledger.registry()
        rows = [
            row
            for row in registry.get("rows") or []
            if row.get("price_status") in ("unpriced", "unidentified")
        ]
        if not rows:
            return "【模型未计价】所有出现过的模型都有可用价格。"
        lines = [f"【模型未计价 · {len(rows)} 个】"]
        for row in rows[:12]:
            lines.append(
                f"{row.get('model') or '—'}（{row.get('provider_id') or '无渠道'}）· "
                f"{row.get('requests', 0)} 次 · {_price_label(row)}"
            )
            note = str(row.get("note") or "").strip()
            if note:
                lines.append(f"    {note}")
        lines.append("可在「模型账本 → 价格中心」手工填价；官方渠道模型会在每日同步里自动补价。")
        return "\n".join(lines)

    def _render_registry(self) -> str:
        ledger = self._ledger(self._basis())
        registry = ledger.registry()
        start, end = self._stats_range()
        overview = ledger.overview(start, end)
        totals = overview.get("totals") or {}
        lines = [
            "【模型识别】",
            f"识别覆盖率 {totals.get('identification_coverage', 0)}% · "
            f"自动计价覆盖率 {totals.get('auto_pricing_coverage', 0)}% · "
            f"已识别 {totals.get('identified', 0)}/{totals.get('requests', 0)} 次",
        ]
        resolver = self._resolver()
        seen_sources: list[str] = []
        for row in registry.get("rows") or []:
            source_id = str((row.get("channel") or {}).get("source_id") or "")
            if source_id and source_id not in seen_sources:
                seen_sources.append(source_id)
        for source_id in seen_sources[:8]:
            channel = resolver.resolve(source_id)
            mark = "官方" if channel.official else ("第三方" if channel.known else "未知")
            lines.append(f"  渠道 {source_id} → {channel.host or '—'} · {mark}")
        lines.append("")
        for row in (registry.get("rows") or [])[:12]:
            lines.append(
                f"{row.get('model') or '—':<24} {row.get('requests', 0):>4} 次 · "
                f"{_REGISTRY_LABEL.get(str(row.get('registry')), row.get('registry') or '—')} · "
                f"{_price_label(row)}"
            )
        lines.append("说明：官方渠道且模型在官方目录里才会自动计价；第三方中转仅显示参考价。")
        return "\n".join(lines)

    # ------------------------------------------------------------------ 清理
    async def terminate(self):
        """插件卸载/重载时取消后台价格与节假日同步任务。"""
        task = getattr(self, "_ledger_task", None)
        if task is not None and not task.done():
            task.cancel()
        holiday_task = getattr(self, "_holiday_task", None)
        if holiday_task is not None and not holiday_task.done():
            holiday_task.cancel()
        for pending in list(getattr(self, "_ledger_tasks", set()) or set()):
            if not pending.done():
                pending.cancel()
