const bridge = window.AstrBotPluginView;
const el = (id) => document.getElementById(id);

const state = {
  tab: "sessions",
  data: null,
  stats: null,
  cid: null,
  query: "",
  preset: "today", // 默认显示当天费用（支持 today / yesterday / 7d / 14d / 30d / custom）
  startDate: "",
  endDate: "",
  todayDate: "",
  days: 1,
  metric: "cost",
  basis: null, // 首次不传，遵循后端插件配置的默认 billing_mode
  timer: null,
  loadSeq: 0,
  statsSeq: 0,
  savedSubtitle: null,
  savedSubtitleTitle: null,
};

/* ---------------------------------------------------------------- 格式化 */

const trimZero = (text) => text.replace(/\.?0+$/, "");

function formatTokens(value) {
  if (value == null) return "—";
  const n = Math.max(0, Math.round(value));
  if (n >= 1000000) return `${trimZero((n / 1000000).toFixed(2))}M`;
  if (n >= 10000) return `${trimZero((n / 1000).toFixed(1))}K`;
  return n.toLocaleString("zh-CN");
}

function formatMoney(value) {
  if (value == null) return "—";
  if (value <= 0) return "¥0";
  if (value < 0.01) return `¥${value.toFixed(4)}`;
  if (value < 1) return `¥${trimZero(value.toFixed(3))}`;
  return `¥${value.toFixed(2)}`;
}

function formatRate(value) {
  if (value == null || Number.isNaN(value)) return "—";
  const n = Math.round(value * 10) / 10;
  return Number.isInteger(n) ? `${n}%` : `${n.toFixed(1)}%`;
}

function formatPrice(value) {
  return `¥${Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 4 })}`;
}

function formatDuration(seconds) {
  if (!seconds || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${trimZero(seconds.toFixed(1))}s`;
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}m${total % 60}s`;
}

function kindClass(kind) {
  if (kind === "私聊") return "friend";
  if (kind === "群聊") return "group";
  if (kind === "频道") return "guild";
  return "";
}

/* ---------------------------------------------------------------- Tooltip */

const tipEl = el("tooltip");

function showTooltip(event, title, rows, badgeText = "") {
  if (!tipEl) return;
  tipEl.replaceChildren();

  const head = document.createElement("div");
  head.className = "tt-title";
  const titleSpan = document.createElement("span");
  titleSpan.textContent = title;
  head.append(titleSpan);
  if (badgeText) {
    const b = document.createElement("span");
    b.className = "mini-badge ok";
    b.textContent = badgeText;
    head.append(b);
  }
  tipEl.append(head);

  rows.forEach(([k, v, cls]) => {
    const row = document.createElement("div");
    row.className = "tt-row";
    const key = document.createElement("span");
    key.textContent = k;
    const val = document.createElement("strong");
    val.textContent = v;
    if (cls) val.className = cls;
    row.append(key, val);
    tipEl.append(row);
  });

  tipEl.hidden = false;
  moveTooltip(event);
}

function moveTooltip(event) {
  if (!tipEl || tipEl.hidden) return;
  const pad = 14;
  const rect = tipEl.getBoundingClientRect();
  let x = event.clientX + 14;
  let y = event.clientY - rect.height - 12;
  if (x + rect.width > window.innerWidth - pad) {
    x = Math.max(pad, event.clientX - rect.width - 14);
  }
  if (y < pad) {
    y = Math.min(window.innerHeight - rect.height - pad, event.clientY + 18);
  }
  tipEl.style.left = `${x}px`;
  tipEl.style.top = `${y}px`;
}

function hideTooltip() {
  if (tipEl) tipEl.hidden = true;
}

/* ---------------------------------------------------------------- 口径同步 */

function syncBasisUI(basis, peak) {
  const effective = basis === "list" ? "list" : "official";
  state.basis = effective;
  el("basis-official").classList.toggle("active", effective === "official");
  el("basis-list").classList.toggle("active", effective === "list");
  if (effective === "list") {
    el("basis-hint").textContent = "原价口径 · 不套峰谷折扣（上限估算）";
  } else if (peak && peak.enabled) {
    el("basis-hint").textContent = `官方峰谷口径 · 峰时 ${peak.windows} 原价，其余 ${trimZero(String(peak.discount * 10))} 折`;
  } else {
    el("basis-hint").textContent = "官方口径 · 未启用峰谷折扣";
  }
}

/* ---------------------------------------------------------------- 概览 */

function renderSummary(summary) {
  if (!summary) return;
  const today = summary.today || {};
  const week = summary.week || {};
  const month = summary.month || {};
  const all = summary.all || {};
  const peak = summary.peak || {};

  if (summary.basis) {
    syncBasisUI(summary.basis, peak);
  }

  // 今日
  el("ov-today").textContent = formatMoney(today.cost);
  el("ov-today-note").textContent = `${(today.requests || 0).toLocaleString("zh-CN")} 次 · 命中 ${formatRate(today.rate)}`;
  const todayTag = el("ov-today-tag");
  if ((today.peak_saved || 0) > 0.0001) {
    todayTag.hidden = false;
    todayTag.className = "ov-tag ok";
    todayTag.textContent = `谷时省 ${formatMoney(today.peak_saved)}`;
  } else {
    todayTag.hidden = true;
  }

  // 本周（自然周：周一至今）
  el("ov-week").textContent = formatMoney(week.cost);
  el("ov-week-tag").textContent = week.range_label || "周一至今";
  el("ov-week-note").textContent = `${(week.requests || 0).toLocaleString("zh-CN")} 次 · 命中 ${formatRate(week.rate)}`;

  // 本月
  el("ov-month").textContent = formatMoney(month.cost);
  el("ov-month-tag").textContent = month.range_label || "本月";
  el("ov-month-note").textContent = `${(month.requests || 0).toLocaleString("zh-CN")} 次 · 命中 ${formatRate(month.rate)}`;

  // 累计
  el("ov-all").textContent = formatMoney(all.cost);
  el("ov-all-tag").textContent = all.active_days ? `${all.active_days} 天` : "";
  el("ov-all-note").textContent =
    `${(all.requests || 0).toLocaleString("zh-CN")} 次`
    + (all.since ? ` · 始于 ${all.since.slice(5)}` : "");

  // 缓存命中
  el("ov-rate").textContent = formatRate(all.rate);
  const rateTag = el("ov-rate-tag");
  if ((all.peak_saved || 0) > 0.01) {
    rateTag.hidden = false;
    rateTag.textContent = `谷时省 ${formatMoney(all.peak_saved)}`;
  } else {
    rateTag.hidden = true;
  }
  el("ov-rate-note").textContent = `缓存省下约 ${formatMoney(all.saved)}`;

  // 峰谷状态胶囊（独立常驻，与预算条完全解耦）
  const peakPill = el("peak");
  const peakText = el("peak-text");
  if (peak.enabled) {
    peakPill.hidden = false;
    const applied = peak.applied !== false;
    const discountLabel = `${trimZero(String(peak.discount * 10))}折`;
    if (!applied) {
      peakPill.className = "peak-pill muted";
      peakText.textContent = `当前${peak.label}（原价口径）· ${peak.until} 后切换`;
    } else if (peak.active) {
      peakPill.className = "peak-pill peak";
      peakText.textContent = `峰时原价 · ${peak.until} 后切谷时`;
    } else {
      peakPill.className = "peak-pill offpeak";
      peakText.textContent = `谷时 ${discountLabel} · ${peak.until} 后切峰时`;
    }
    peakPill.title = `峰时规则：${peak.schedule || peak.windows}，其余时段 ${discountLabel}`;
  } else {
    peakPill.hidden = true;
  }

  // 预算条（仅配置了日/月预算时显示）
  const budget = summary.budget || {};
  const hasDaily = Boolean(budget.daily);
  const hasMonthly = Boolean(budget.monthly);
  const hasBudget = hasDaily || hasMonthly;
  el("budget-strip").hidden = !hasBudget;
  if (hasBudget) {
    el("budget-day-row").hidden = !hasDaily;
    el("budget-month-row").hidden = !hasMonthly;
    if (hasDaily) setBudget("day", budget.daily_used, budget.daily);
    if (hasMonthly) setBudget("month", budget.monthly_used, budget.monthly);
  }
}

function setBudget(key, used, limit) {
  const fill = el(`budget-${key}`);
  const text = el(`budget-${key}-text`);
  const amount = el(`budget-${key}-amount`);
  const rate = limit ? (used / limit) * 100 : 0;
  fill.style.width = `${Math.min(100, Math.max(0, rate))}%`;
  fill.className = "budget-fill" + (rate >= 100 ? " over" : rate >= 80 ? " warn" : "");
  text.textContent = `${Math.round(rate)}%`;
  const remain = Math.max(0, limit - used);
  amount.textContent = `${formatMoney(used)} / ${formatMoney(limit)}（余 ${formatMoney(remain)}）`;
}

/* ---------------------------------------------------------------- 会话列表与详情 */

function matches(item, query) {
  if (!query) return true;
  return [item.label, item.title, item.umo, item.kind].some((value) =>
    String(value || "").toLowerCase().includes(query),
  );
}

function buildRow(item, activeCid) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "session" + (item.cid === activeCid ? " active" : "");
  row.setAttribute("role", "listitem");

  const head = document.createElement("span");
  head.className = "session-head";

  const titleWrap = document.createElement("span");
  titleWrap.className = "session-title-wrap";
  if (item.kind) {
    const badge = document.createElement("span");
    badge.className = `kind-badge ${kindClass(item.kind)}`;
    badge.textContent = item.kind;
    titleWrap.append(badge);
  }
  const name = document.createElement("span");
  name.className = "session-name";
  name.textContent = item.label;
  name.title = item.label;
  titleWrap.append(name);

  const num = document.createElement("span");
  num.className = "session-num";
  num.textContent = item.has_stats
    ? formatTokens(item.ctx)
    : `≈${formatTokens(item.estimated_ctx)}`;

  head.append(titleWrap, num);

  const sub = document.createElement("span");
  sub.className = "session-sub";
  const bits = [`${(item.messages || 0).toLocaleString("zh-CN")} 条消息`];
  if (item.updated) bits.push(item.updated);
  sub.textContent = bits.join(" · ");

  const foot = document.createElement("span");
  foot.className = "session-foot";

  const rateWrap = document.createElement("span");
  rateWrap.className = "session-rate-wrap";
  if (item.has_stats) {
    const track = document.createElement("span");
    track.className = "mini-track";
    const fill = document.createElement("span");
    fill.className = "mini-fill";
    fill.style.width = `${Math.min(100, Math.max(0, item.rate || 0))}%`;
    track.append(fill);
    const rateLabel = document.createElement("span");
    rateLabel.textContent = `命中 ${formatRate(item.rate)}`;
    rateWrap.append(track, rateLabel);
  } else {
    rateWrap.textContent = "无请求记录";
  }

  const cost = document.createElement("span");
  cost.className = "session-cost";
  cost.textContent = item.cost_total != null ? `累计 ${formatMoney(item.cost_total)}` : "";

  foot.append(rateWrap, cost);
  row.append(head, sub, foot);
  row.addEventListener("click", () => select(item.cid));
  return row;
}

function renderList() {
  const data = state.data;
  if (!data) return;
  const query = state.query.trim().toLowerCase();
  const sessions = (data.sessions || []).filter((item) => matches(item, query));
  const activeCid = data.selected ? data.selected.cid : null;
  const list = el("list");
  list.replaceChildren(...sessions.map((item) => buildRow(item, activeCid)));
  if (!sessions.length) {
    const hint = document.createElement("p");
    hint.className = "empty";
    hint.style.padding = "32px 12px";
    hint.textContent = query ? "没有匹配的会话" : "还没有会话记录";
    list.append(hint);
  }
}

function renderDetail() {
  const data = state.data;
  const selected = data ? data.selected : null;
  el("empty").hidden = Boolean(selected);
  el("detail").hidden = !selected;
  if (!selected) {
    el("empty").textContent =
      data && (data.sessions || []).length ? "在左侧选一个会话" : "还没有任何会话记录";
    return;
  }

  const model = selected.model || "模型未记录";
  el("name").textContent = selected.label;
  el("name").title = selected.label;
  el("model").textContent = model;
  el("model").title = model;

  const detailKind = el("detail-kind");
  if (selected.kind) {
    detailKind.hidden = false;
    detailKind.className = `kind-badge ${kindClass(selected.kind)}`;
    detailKind.textContent = selected.kind;
  } else {
    detailKind.hidden = true;
  }

  const meta = [`${(selected.messages || 0).toLocaleString("zh-CN")} 条消息`];
  if (selected.updated) meta.push(`最后活跃 ${selected.updated}`);
  el("meta").textContent = meta.join(" · ");

  const maxCtx = data.max_ctx || 0;
  const costBadge = el("cost-badge");

  if (selected.has_stats) {
    const ctx = selected.ctx || 0;
    const capPct = maxCtx ? (ctx / maxCtx) * 100 : 0;
    el("ctx").textContent = formatTokens(ctx);
    el("ctx-note").textContent = maxCtx
      ? `占上限 ${formatRate(capPct)}`
      : `输出 ${formatTokens(selected.out)}`;
    el("rate").textContent = formatRate(selected.rate);
    el("rate-note").textContent =
      `${formatTokens(selected.hit)} 命中 / ${formatTokens(selected.miss)} 未命中`;
    el("cost").textContent = formatMoney(selected.cost);
    el("cost-note").textContent = `全未命中约 ${formatMoney(selected.cost_miss)}`;

    if (selected.factor != null && selected.factor < 0.999) {
      costBadge.hidden = false;
      costBadge.textContent = `谷 ${trimZero(String(selected.factor * 10))}折`;
      costBadge.title = `原价 ${formatMoney(selected.cost_gross)}`;
    } else {
      costBadge.hidden = true;
    }

    const hitPct = ctx ? (selected.hit / ctx) * 100 : 0;
    const missPct = ctx ? (selected.miss / ctx) * 100 : 0;
    el("bar-hit").style.width = `${hitPct}%`;
    el("bar-miss").style.width = `${missPct}%`;
    el("hit-split").textContent = `${formatRate(selected.rate)}（${formatTokens(selected.hit)} / ${formatTokens(ctx)}）`;

    const capBlock = el("capacity-block");
    if (maxCtx > 0) {
      capBlock.hidden = false;
      el("capacity").textContent = `${formatTokens(ctx)} / ${formatTokens(maxCtx)}（${formatRate(capPct)}）`;
      const capBar = el("bar-cap");
      capBar.style.width = `${Math.min(100, Math.max(0, capPct))}%`;
      capBar.className = "bar-cap" + (capPct >= 90 ? " over" : capPct >= 70 ? " warn" : "");
    } else {
      capBlock.hidden = true;
    }
  } else {
    el("ctx").textContent = `≈${formatTokens(selected.estimated_ctx)}`;
    el("ctx-note").textContent = "按消息字数估算";
    el("rate").textContent = "—";
    el("rate-note").textContent = "还没有请求记录";
    el("cost").textContent = "—";
    el("cost-note").textContent = "";
    costBadge.hidden = true;
    el("bar-hit").style.width = "0";
    el("bar-miss").style.width = "0";
    el("hit-split").textContent = "暂无记录";
    el("capacity-block").hidden = true;
  }

  if (selected.cost_total != null) {
    el("cost-total").textContent = formatMoney(selected.cost_total);
    el("cost-total-note").textContent =
      `${(selected.requests_total || 0).toLocaleString("zh-CN")} 次请求 · 命中 ${formatRate(selected.rate_total)}`;
  } else {
    el("cost-total").textContent = "—";
    el("cost-total-note").textContent = "还没有请求记录";
  }

  const recent = selected.recent || [];
  el("recent-hint").textContent = recent.length ? `最新 ${recent.length} 条` : "";
  renderRecent(recent);
}

function cell(text, className) {
  const td = document.createElement("td");
  if (className) td.className = className;
  td.textContent = text;
  return td;
}

function statusBadge(status) {
  const s = String(status || "").toLowerCase();
  const badge = document.createElement("span");
  if (s === "aborted") {
    badge.className = "mini-badge warn";
    badge.textContent = "中断";
  } else {
    badge.className = "mini-badge error";
    badge.textContent = s === "error" ? "失败" : (status || "异常");
  }
  return badge;
}

function renderRecent(rows) {
  const body = el("recent");
  if (!rows.length) {
    body.replaceChildren(emptyRow(6, "这个会话还没有请求记录"));
    return;
  }
  body.replaceChildren(
    ...rows.map((row) => {
      const tr = document.createElement("tr");
      const failed = row.ok === false;
      if (failed) tr.className = "row-failed";

      const costTd = document.createElement("td");
      costTd.className = "num";
      if (failed && !row.ctx) {
        costTd.textContent = "—";
      } else {
        const wrap = document.createElement("span");
        wrap.className = "cost-cell";
        if (row.factor != null && row.factor < 0.999) {
          const disc = document.createElement("span");
          disc.className = "mini-badge ok";
          disc.textContent = "谷";
          disc.title = `谷时 ${trimZero(String(row.factor * 10))} 折（原价 ${formatMoney(row.cost_gross)}）`;
          wrap.append(disc);
        }
        const price = document.createElement("span");
        price.textContent = formatMoney(row.cost);
        wrap.append(price);
        costTd.append(wrap);
      }

      const modelTd = document.createElement("td");
      modelTd.className = "model";
      if (failed) {
        modelTd.append(statusBadge(row.status));
        if (row.model) {
          const sp = document.createElement("span");
          sp.style.marginLeft = "6px";
          sp.textContent = row.model;
          modelTd.append(sp);
        }
      } else {
        modelTd.textContent = row.model || "—";
        modelTd.title = row.model || "";
      }

      tr.append(
        cell(row.at || "—"),
        cell(failed && !row.ctx ? "—" : formatTokens(row.ctx), "num"),
        cell(failed && !row.ctx ? "—" : formatRate(row.rate), "num"),
        cell(failed && !row.out ? "—" : formatTokens(row.out), "num"),
        costTd,
        modelTd,
      );
      return tr;
    }),
  );
}

/* ---------------------------------------------------------------- 统计图表 */

function metricValue(item, metric) {
  if (metric === "requests") return item.requests || 0;
  if (metric === "ctx") return item.ctx || 0;
  return item.cost || 0;
}

function formatAxisVal(value, metric) {
  if (metric === "requests") return value >= 1000 ? `${trimZero((value / 1000).toFixed(1))}K` : String(Math.round(value));
  if (metric === "ctx") return formatTokens(value);
  if (value <= 0) return "¥0";
  if (value >= 10) return `¥${Math.round(value)}`;
  if (value >= 1) return `¥${trimZero(value.toFixed(1))}`;
  return formatMoney(value);
}

function formatShortVal(value, metric) {
  if (value <= 0) return "";
  if (metric === "requests") return String(value);
  if (metric === "ctx") return formatTokens(value);
  return formatMoney(value);
}

function shiftIsoDate(isoDate, deltaDays) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(y, m - 1, d + deltaDays);
  const yy = dt.getFullYear();
  const mm = String(dt.getMonth() + 1).padStart(2, "0");
  const dd = String(dt.getDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

function localTodayIso() {
  const dt = new Date();
  const yy = dt.getFullYear();
  const mm = String(dt.getMonth() + 1).padStart(2, "0");
  const dd = String(dt.getDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

function baseTodayIso() {
  return state.todayDate || (state.data && state.data.now ? state.data.now.slice(0, 10) : "") || localTodayIso();
}

function detectPreset(start, end) {
  const today = baseTodayIso();
  if (!start || !end) return "today";
  if (start === today && end === today) return "today";
  const yesterday = shiftIsoDate(today, -1);
  if (start === yesterday && end === yesterday) return "yesterday";
  if (end === today) {
    if (start === shiftIsoDate(today, -6)) return "7d";
    if (start === shiftIsoDate(today, -13)) return "14d";
    if (start === shiftIsoDate(today, -29)) return "30d";
  }
  return "custom";
}

function syncDateInputs(start, end) {
  const today = baseTodayIso();
  const sEl = el("date-start");
  const eEl = el("date-end");
  if (sEl) {
    sEl.max = today;
    if (start) sEl.value = start;
  }
  if (eEl) {
    eEl.max = today;
    if (end) eEl.value = end;
  }
}

function syncPresetUI(preset) {
  state.preset = preset;
  document.querySelectorAll("#range-group .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.preset === preset);
  });
}

function applyPreset(preset) {
  const today = baseTodayIso();
  syncPresetUI(preset);
  if (preset === "today") {
    state.startDate = today;
    state.endDate = today;
    state.days = 1;
    syncDateInputs(today, today);
    loadStats({ days: 1, start: today, end: today });
    return;
  }
  if (preset === "yesterday") {
    const y = shiftIsoDate(today, -1);
    state.startDate = y;
    state.endDate = y;
    state.days = 1;
    syncDateInputs(y, y);
    loadStats({ start: y, end: y });
    return;
  }
  const map = { "7d": 7, "14d": 14, "30d": 30 };
  const days = map[preset] || 1;
  const start = shiftIsoDate(today, -(days - 1));
  state.startDate = start;
  state.endDate = today;
  state.days = days;
  syncDateInputs(start, today);
  loadStats({ days });
}

function applyCustomDateRange(start, end) {
  if (!start && !end) return;
  let s = start || end;
  let e = end || start;
  if (s > e) [s, e] = [e, s];
  state.startDate = s;
  state.endDate = e;
  const preset = detectPreset(s, e);
  syncPresetUI(preset);
  syncDateInputs(s, e);
  loadStats({ start: s, end: e });
}

function renderTrend(data) {
  const svg = el("trend");
  const NS = "http://www.w3.org/2000/svg";
  const W = 760;
  const H = 232;
  const left = 50;
  const right = 14;
  const top = 22;
  const bottom = 32;
  const plotW = W - left - right;
  const plotH = H - top - bottom;
  const metric = state.metric;

  const range = (data && data.range) || {};
  const singleDay = Boolean(range.single_day);
  const peak = (data && data.peak) || {};
  const hasPeakRule = Boolean(peak.enabled);
  const items = singleDay ? (data.by_hour || []) : (data.series || []);

  el("trend-title").textContent = singleDay ? "当日费用趋势（按小时）" : "每日费用趋势";
  el("trend-range-badge").textContent = range.label || (singleDay ? "当天" : `近 ${data.days || 1} 天`);
  el("trend-hour-legend").hidden = !(singleDay && hasPeakRule);
  el("trend-drill-hint").hidden = singleDay || items.length <= 1;

  svg.replaceChildren();

  // 渐变定义
  const defs = document.createElementNS(NS, "defs");
  const makeGrad = (id, c1, o1, c2, o2) => {
    const g = document.createElementNS(NS, "linearGradient");
    g.setAttribute("id", id);
    g.setAttribute("x1", "0");
    g.setAttribute("y1", "0");
    g.setAttribute("x2", "0");
    g.setAttribute("y2", "1");
    const s1 = document.createElementNS(NS, "stop");
    s1.setAttribute("offset", "0%");
    s1.setAttribute("stop-color", c1);
    s1.setAttribute("stop-opacity", o1);
    const s2 = document.createElementNS(NS, "stop");
    s2.setAttribute("offset", "100%");
    s2.setAttribute("stop-color", c2);
    s2.setAttribute("stop-opacity", o2);
    g.append(s1, s2);
    return g;
  };
  defs.append(
    makeGrad("trendGrad", "var(--primary)", "0.9", "var(--primary)", "0.35"),
    makeGrad("trendTodayGrad", "var(--primary)", "1", "#38bdf8", "0.7"),
    makeGrad("trendPeakGrad", "var(--warn)", "0.95", "var(--warn)", "0.4"),
    makeGrad("trendOffpeakGrad", "var(--ok)", "0.92", "var(--ok)", "0.38"),
  );
  svg.append(defs);

  const values = items.map((item) => metricValue(item, metric));
  const rawMax = Math.max(0, ...values);
  const max = rawMax > 0 ? rawMax * 1.14 : (metric === "cost" ? 0.01 : 1);
  const step = items.length ? plotW / items.length : plotW;
  const barW = Math.max(4, Math.min(34, step * (singleDay ? 0.66 : 0.62)));

  // 横向参考线（3 档）
  for (let g = 0; g <= 2; g += 1) {
    const y = top + (plotH * g) / 2;
    const line = document.createElementNS(NS, "line");
    line.setAttribute("x1", left);
    line.setAttribute("x2", W - right);
    line.setAttribute("y1", y);
    line.setAttribute("y2", y);
    line.setAttribute("class", "grid");
    svg.append(line);

    const label = document.createElementNS(NS, "text");
    label.setAttribute("x", left - 8);
    label.setAttribute("y", y + 3.5);
    label.setAttribute("text-anchor", "end");
    label.setAttribute("class", "axis");
    label.textContent = formatAxisVal(max * (1 - g / 2), metric);
    svg.append(label);
  }

  // 空数据居中提示
  const nonZeroSum = values.reduce((a, b) => a + b, 0);
  if (nonZeroSum <= 0) {
    const emptyText = document.createElementNS(NS, "text");
    emptyText.setAttribute("x", left + plotW / 2);
    emptyText.setAttribute("y", top + plotH / 2);
    emptyText.setAttribute("text-anchor", "middle");
    emptyText.setAttribute("class", "axis");
    emptyText.textContent = singleDay ? "这一天暂无请求记录" : "所选区间暂无请求记录";
    svg.append(emptyText);
  }

  // 平均值参考虚线（单日模式按有请求的小时均摊，多日模式按区间日均）
  if (items.length > 1 && nonZeroSum > 0) {
    const avg = singleDay
      ? nonZeroSum / Math.max(1, values.filter((v) => v > 0).length)
      : nonZeroSum / items.length;
    const avgY = top + plotH - (avg / max) * plotH;
    const avgLine = document.createElementNS(NS, "line");
    avgLine.setAttribute("x1", left);
    avgLine.setAttribute("x2", W - right);
    avgLine.setAttribute("y1", avgY);
    avgLine.setAttribute("y2", avgY);
    avgLine.setAttribute("class", "avg-line");
    svg.append(avgLine);

    const avgLabel = document.createElementNS(NS, "text");
    avgLabel.setAttribute("x", W - right - 2);
    avgLabel.setAttribute("y", Math.max(top + 10, avgY - 4));
    avgLabel.setAttribute("text-anchor", "end");
    avgLabel.setAttribute("class", "avg-label");
    avgLabel.textContent = `${singleDay ? "活跃时均" : "日均"} ${formatShortVal(avg, metric)}`;
    svg.append(avgLabel);
  }

  const todayIso = baseTodayIso();
  const showTopLabels = !singleDay && items.length <= 14;

  items.forEach((item, index) => {
    const val = values[index];
    const h = val > 0 ? Math.max(3, (val / max) * plotH) : 0;
    const slotX = left + step * index;
    const x = slotX + (step - barW) / 2;
    const y = top + plotH - h;
    const isToday = !singleDay && item.day === todayIso;

    const group = document.createElementNS(NS, "g");
    group.setAttribute("class", "trend-group");

    const bg = document.createElementNS(NS, "rect");
    bg.setAttribute("x", slotX + 1);
    bg.setAttribute("y", top);
    bg.setAttribute("width", Math.max(2, step - 2));
    bg.setAttribute("height", plotH);
    bg.setAttribute("rx", 4);
    bg.setAttribute("class", "trend-hover-bg");
    group.append(bg);

    if (h > 0) {
      const bar = document.createElementNS(NS, "rect");
      bar.setAttribute("x", x);
      bar.setAttribute("y", y);
      bar.setAttribute("width", barW);
      bar.setAttribute("height", h);
      bar.setAttribute("rx", Math.min(4, barW / 2));
      let barCls = "trend-bar";
      if (singleDay && hasPeakRule) {
        barCls += item.is_peak_hour ? " is-peak" : " is-offpeak";
      } else if (isToday) {
        barCls += " today";
      }
      bar.setAttribute("class", barCls);
      group.append(bar);

      if (showTopLabels) {
        const valText = document.createElementNS(NS, "text");
        valText.setAttribute("x", x + barW / 2);
        valText.setAttribute("y", Math.max(12, y - 5));
        valText.setAttribute("text-anchor", "middle");
        valText.setAttribute("class", "val-label");
        valText.textContent = formatShortVal(val, metric);
        group.append(valText);
      }
    }

    const hit = document.createElementNS(NS, "rect");
    hit.setAttribute("x", slotX);
    hit.setAttribute("y", top);
    hit.setAttribute("width", step);
    hit.setAttribute("height", plotH + bottom);
    hit.setAttribute("class", "trend-hit");
    hit.addEventListener("mouseenter", (event) => {
      if (singleDay) {
        const hh = String(item.hour).padStart(2, "0");
        const rows = [
          ["花费", formatMoney(item.cost)],
          ["请求数", `${(item.requests || 0).toLocaleString("zh-CN")} 次`],
          ["上下文", formatTokens(item.ctx)],
          ["缓存命中", formatRate(item.rate)],
          ["缓存省下", formatMoney(item.saved), "ok"],
        ];
        if ((item.peak_saved || 0) > 0.0001) {
          rows.push(["谷时省下", `${formatMoney(item.peak_saved)}（原 ${formatMoney(item.gross)}）`, "ok"]);
        }
        if (hasPeakRule) {
          rows.push(["计价时段", item.is_peak_hour ? "峰时（原价）" : "谷时（折扣）", item.is_peak_hour ? "" : "ok"]);
        }
        showTooltip(event, `${range.start || ""} ${hh}:00 – ${hh}:59`, rows);
      } else {
        const rows = [
          ["花费", formatMoney(item.cost)],
          ["请求数", `${(item.requests || 0).toLocaleString("zh-CN")} 次`],
          ["上下文", formatTokens(item.ctx)],
          ["缓存命中", formatRate(item.rate)],
          ["缓存省下", formatMoney(item.saved), "ok"],
        ];
        if ((item.peak_saved || 0) > 0.0001) {
          rows.push(["谷时省下", `${formatMoney(item.peak_saved)}（原 ${formatMoney(item.gross)}）`, "ok"]);
        }
        showTooltip(event, `${item.day} · 周${item.weekday}`, rows, isToday ? "今天" : "点击下钻");
      }
    });
    hit.addEventListener("mousemove", moveTooltip);
    hit.addEventListener("mouseleave", hideTooltip);
    if (!singleDay && item.day) {
      hit.addEventListener("click", () => {
        hideTooltip();
        applyCustomDateRange(item.day, item.day);
      });
    }
    group.append(hit);

    const showX = singleDay
      ? item.hour % 2 === 0 || item.hour === 23
      : items.length <= 14 || index % Math.ceil(items.length / 10) === 0 || index === items.length - 1;
    if (showX) {
      const label = document.createElementNS(NS, "text");
      label.setAttribute("x", x + barW / 2);
      label.setAttribute("y", H - 10);
      label.setAttribute("text-anchor", "middle");
      label.setAttribute("class", "axis");
      label.textContent = singleDay ? String(item.hour).padStart(2, "0") : (isToday ? "今天" : item.label);
      group.append(label);
    }

    svg.append(group);
  });
}

function shareCell(share) {
  const td = document.createElement("td");
  td.className = "num";
  const wrap = document.createElement("span");
  wrap.className = "share-cell";
  const track = document.createElement("span");
  track.className = "share-bar";
  const fill = document.createElement("span");
  fill.className = "share-bar-fill";
  fill.style.width = `${Math.min(100, Math.max(0, share || 0))}%`;
  track.append(fill);
  const txt = document.createElement("span");
  txt.textContent = `${share || 0}%`;
  wrap.append(track, txt);
  td.append(wrap);
  return td;
}

function emptyRow(cols, text) {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = cols;
  td.className = "empty-cell";
  td.textContent = text;
  tr.append(td);
  return tr;
}

function renderStats() {
  const data = state.stats;
  if (!data) return;
  const win = data.window || {};
  const range = data.range || {};
  const singleDay = Boolean(range.single_day);
  const models = data.by_model || [];
  const plugins = data.by_plugin || [];
  const kinds = data.by_kind || [];
  const hours = data.by_hour || [];
  const failures = data.failures || [];
  const latency = data.latency || {};
  const peak = data.peak || {};

  const peakSaved = win.peak_saved || 0;
  const basisNote = data.basis === "list" ? "原价口径 · 不含峰谷折扣" : "";
  const rangePrefix = range.label || `近 ${data.days} 天`;
  el("trend-note").textContent =
    `${rangePrefix} 共 ${formatMoney(win.cost)} · ${(win.requests || 0).toLocaleString("zh-CN")} 次请求`
    + ` · 命中 ${formatRate(win.rate)} · 缓存省下 ${formatMoney(win.saved)}`
    + (peakSaved > 0.0001 ? ` · 谷时省 ${formatMoney(peakSaved)}（原价 ${formatMoney(win.gross)}）` : "")
    + (basisNote ? ` · ${basisNote}` : "");

  renderTrend(data);
  renderSummary({
    basis: data.basis,
    today: data.today,
    week: data.week,
    month: data.month,
    all: data.all,
    budget: data.budget,
    peak,
  });

  // 模型分布
  el("model-note").textContent = `共 ${models.length} 个`;
  el("model-rows").replaceChildren(
    ...(models.length
      ? models.map((item) => {
          const tr = document.createElement("tr");
          const m = cell(item.model, "model");
          m.title = item.model;
          tr.append(
            m,
            cell((item.requests || 0).toLocaleString("zh-CN"), "num"),
            cell(formatMoney(item.cost), "num"),
            shareCell(item.share),
            cell(formatRate(item.rate), "num"),
          );
          return tr;
        })
      : [emptyRow(5, "这段时间没有请求")]),
  );

  // 调用来源（主对话 vs 各插件）
  el("plugin-note").textContent = `${plugins.length} 项`;
  el("plugin-rows").replaceChildren(
    ...(plugins.length
      ? plugins.map((item) => {
          const tr = document.createElement("tr");
          const nameTd = cell(item.source || "主对话", "model");
          nameTd.title = item.plugin_id || "主对话（原生会话）";
          tr.append(
            nameTd,
            cell((item.requests || 0).toLocaleString("zh-CN"), "num"),
            cell(formatMoney(item.cost), "num"),
            shareCell(item.share),
          );
          return tr;
        })
      : [emptyRow(4, "这段时间没有请求")]),
  );

  // 渠道分布
  el("kind-note").textContent = `${kinds.length} 类`;
  el("kind-rows").replaceChildren(
    ...(kinds.length
      ? kinds.map((item) => {
          const tr = document.createElement("tr");
          const kindTd = document.createElement("td");
          const b = document.createElement("span");
          b.className = `kind-badge ${kindClass(item.kind)}`;
          b.textContent = item.kind || "其他";
          kindTd.append(b);
          tr.append(
            kindTd,
            cell((item.requests || 0).toLocaleString("zh-CN"), "num"),
            cell(formatMoney(item.cost), "num"),
            shareCell(item.share),
          );
          return tr;
        })
      : [emptyRow(4, "这段时间没有请求")]),
  );

  // 24 小时时段分布（单日模式已在主趋势图直接展示逐小时，避免重复；多日模式展示）
  el("hour-panel").hidden = singleDay;
  if (!singleDay) {
    el("hour-legend").hidden = !peak.enabled;
    renderHours(hours, Boolean(peak.enabled));
  }

  // 延迟胶囊 + 失败记录
  const pillsBox = el("latency-pills");
  pillsBox.replaceChildren();
  if (latency.n) {
    [
      ["平均", formatDuration(latency.avg)],
      ["P50", formatDuration(latency.p50)],
      ["P95", formatDuration(latency.p95)],
      ["样本", `${latency.n.toLocaleString("zh-CN")} 次`],
    ].forEach(([label, val]) => {
      const pill = document.createElement("span");
      pill.className = "lat-pill";
      const s = document.createElement("span");
      s.textContent = label;
      const st = document.createElement("strong");
      st.textContent = val;
      pill.append(s, st);
      pillsBox.append(pill);
    });
  }

  el("fail-rows").replaceChildren(
    ...(failures.length
      ? failures.map((item) => {
          const tr = document.createElement("tr");
          const stTd = document.createElement("td");
          stTd.append(statusBadge(item.status));
          tr.append(
            cell(item.at || "—"),
            cell(item.source || "主对话"),
            cell(item.model || "—", "model"),
            cell(item.kind || "—"),
            stTd,
          );
          return tr;
        })
      : [emptyRow(5, "这段时间没有失败请求，状态良好")]),
  );
}

function renderHours(hours, hasPeakRule) {
  const box = el("hour-chart");
  const max = Math.max(0.0001, ...hours.map((item) => item.cost || 0));
  box.replaceChildren(
    ...hours.map((item) => {
      const col = document.createElement("div");
      col.className = "hour-col";

      const wrap = document.createElement("div");
      wrap.className = "hour-bar-wrap";

      const bar = document.createElement("span");
      const hasCost = (item.cost || 0) > 0;
      let cls = "hour-bar";
      if (!hasCost) {
        cls += " zero";
      } else if (hasPeakRule) {
        cls += item.is_peak_hour ? " is-peak" : " is-offpeak";
      }
      bar.className = cls;
      const ratio = (item.cost || 0) / max;
      bar.style.height = `${hasCost ? Math.max(5, ratio * 100) : 2}%`;
      wrap.append(bar);

      const label = document.createElement("span");
      label.className = "hour-label";
      label.textContent = item.hour % 3 === 0 ? String(item.hour).padStart(2, "0") : "";

      col.append(wrap, label);

      const hh = String(item.hour).padStart(2, "0");
      col.addEventListener("mouseenter", (event) => {
        const rows = [
          ["累计花费", formatMoney(item.cost)],
          ["请求次数", `${(item.requests || 0).toLocaleString("zh-CN")} 次`],
          ["累计上下文", formatTokens(item.ctx)],
        ];
        if (hasPeakRule) {
          rows.push(["工作日时段", item.is_peak_hour ? "峰时（原价）" : "谷时（折扣）", item.is_peak_hour ? "" : "ok"]);
        }
        showTooltip(event, `${hh}:00 – ${hh}:59`, rows);
      });
      col.addEventListener("mousemove", moveTooltip);
      col.addEventListener("mouseleave", hideTooltip);

      return col;
    }),
  );
}

function exportCsv() {
  const data = state.stats;
  if (!data) return;
  const range = data.range || {};
  const singleDay = Boolean(range.single_day);
  const rows = [
    ["统计区间", range.label || `${range.start || ""}~${range.end || ""}`, "计费口径", data.basis_label || data.basis || "official", "导出时间", data.now || ""],
    [],
  ];
  if (singleDay) {
    rows.push(["日期", "时段", "请求", "上下文token", "命中token", "输出token", "命中率%", "花费元", "原价元", "谷时省元", "缓存省下元"]);
    (data.by_hour || []).forEach((item) => {
      const hh = String(item.hour).padStart(2, "0");
      rows.push([
        range.start || "",
        `${hh}:00-${hh}:59`,
        item.requests,
        item.ctx,
        item.hit,
        item.out,
        item.rate,
        item.cost,
        item.gross,
        item.peak_saved,
        item.saved,
      ]);
    });
  } else {
    rows.push(["日期", "星期", "请求", "上下文token", "命中token", "输出token", "命中率%", "花费元", "原价元", "谷时省元", "缓存省下元"]);
    (data.series || []).forEach((item) => {
      rows.push([
        item.day,
        `周${item.weekday || ""}`,
        item.requests,
        item.ctx,
        item.hit,
        item.out,
        item.rate,
        item.cost,
        item.gross,
        item.peak_saved,
        item.saved,
      ]);
    });
  }
  rows.push([]);
  rows.push(["模型", "请求", "花费元", "占比%", "命中率%"]);
  (data.by_model || []).forEach((item) => {
    rows.push([item.model, item.requests, item.cost, item.share, item.rate]);
  });
  rows.push([]);
  rows.push(["调用来源", "插件ID", "请求", "花费元", "占比%"]);
  (data.by_plugin || []).forEach((item) => {
    rows.push([item.source, item.plugin_id || "主对话", item.requests, item.cost, item.share]);
  });
  const text = rows
    .map((row) => row.map((value) => `"${String(value ?? "").replace(/"/g, '""')}"`).join(","))
    .join("\r\n");
  const blob = new Blob(["\ufeff" + text], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  const suffix = range.start && range.end
    ? (range.start === range.end ? range.start : `${range.start}_to_${range.end}`)
    : ((data.series && data.series[data.series.length - 1]?.day) || "export");
  link.download = `ctx-cost-${suffix}.csv`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ---------------------------------------------------------------- 取数（带防竞态序号） */

function setSpinning(on) {
  el("refresh").classList.toggle("spinning", on);
}

async function load(cid = state.cid) {
  if (!bridge) return;
  const seq = ++state.loadSeq;
  setSpinning(true);
  if (!state.data) el("empty").textContent = "正在读取…";
  try {
    const params = { cid: cid || "", recent: 10 };
    if (state.basis) params.basis = state.basis;
    const raw = await bridge.apiGet("overview", params);
    if (seq !== state.loadSeq) return; // 丢弃过期响应
    const data = raw && typeof raw === "object" && "sessions" in raw ? raw : raw && raw.data;
    if (!data || !Array.isArray(data.sessions)) {
      throw new Error("返回数据格式不对");
    }
    state.data = data;
    state.cid = data.selected ? data.selected.cid : (data.sessions[0] || {}).cid || null;
    if (data.now) {
      state.todayDate = data.now.slice(0, 10);
      if (!state.startDate) {
        state.startDate = state.todayDate;
        state.endDate = state.todayDate;
        syncDateInputs(state.todayDate, state.todayDate);
      }
    }
    el("error").hidden = true;
    render();
  } catch (error) {
    if (seq !== state.loadSeq) return;
    el("error").hidden = false;
    el("error").textContent = `读取失败：${(error && error.message) || error}`;
    if (!state.data) el("empty").textContent = "读取失败，请确认插件已启用后重试。";
  } finally {
    if (seq === state.loadSeq) setSpinning(false);
  }
}

async function loadStats(opts = null) {
  if (!bridge) return;
  const seq = ++state.statsSeq;
  setSpinning(true);
  try {
    const params = {};
    if (opts && (opts.start || opts.end)) {
      if (opts.start) params.start = opts.start;
      if (opts.end) params.end = opts.end;
    } else if (opts && opts.days) {
      params.days = opts.days;
    } else if (state.preset === "yesterday" || state.preset === "custom") {
      if (state.startDate) params.start = state.startDate;
      if (state.endDate) params.end = state.endDate;
    } else {
      params.days = state.days || 1;
    }
    if (state.basis) params.basis = state.basis;
    const raw = await bridge.apiGet("stats", params);
    if (seq !== state.statsSeq) return;
    const data = raw && typeof raw === "object" && "series" in raw ? raw : raw && raw.data;
    if (!data || !Array.isArray(data.series)) throw new Error("返回数据格式不对");
    state.stats = data;
    if (data.today_date) state.todayDate = data.today_date;
    state.days = data.days || 1;
    if (data.range) {
      state.startDate = data.range.start || "";
      state.endDate = data.range.end || "";
      syncDateInputs(state.startDate, state.endDate);
      syncPresetUI(detectPreset(state.startDate, state.endDate));
    }
    el("updated").textContent = data.now ? `更新于 ${data.now.slice(11)}` : "";
    el("error").hidden = true;
    renderStats();
  } catch (error) {
    if (seq !== state.statsSeq) return;
    el("error").hidden = false;
    el("error").textContent = `读取失败：${(error && error.message) || error}`;
  } finally {
    if (seq === state.statsSeq) setSpinning(false);
  }
}

function syncMetricUI(metric) {
  state.metric = metric;
  document.querySelectorAll("[data-metric]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.metric === metric);
  });
  if (state.stats) renderTrend(state.stats);
}

function render() {
  const data = state.data;
  if (!data) return;
  const prices = data.prices || {};
  const dbPath = String(data.db || "");
  const dbName = dbPath.substring(Math.max(dbPath.lastIndexOf("\\"), dbPath.lastIndexOf("/")) + 1) || dbPath;
  const subtitleText =
    `默认单价 未命中 ${formatPrice(prices.miss)} · 命中 ${formatPrice(prices.hit)} · `
    + `输出 ${formatPrice(prices.out)} / 百万 · ${dbName}`;
  const subtitleTitle = `数据库：${data.db || ""}`;
  if (state.tab === "model") {
    state.savedSubtitle = subtitleText;
    state.savedSubtitleTitle = subtitleTitle;
  } else {
    el("subtitle").textContent = subtitleText;
    el("subtitle").title = subtitleTitle;
  }
  el("updated").textContent = data.now ? `更新于 ${data.now.slice(11)}` : "";
  el("count").textContent = `${data.total} 个`;
  renderSummary(data.summary || {});
  renderList();
  renderDetail();
}

function select(cid) {
  if (!cid || cid === state.cid) return;
  state.cid = cid;
  // 先立即高亮选中行，交互零延迟
  if (state.data && state.data.selected) {
    state.data.selected.cid = cid;
    renderList();
  }
  load(cid);
}

const MODEL_TAB_SUBTITLE = "模型账本：按渠道 + 模型独立计价，含费用趋势、价格中心与来源识别。";

function switchTab(tab) {
  const previous = state.tab;
  state.tab = tab;
  hideTooltip();
  const sessions = tab === "sessions";
  const stats = tab === "stats";
  const model = tab === "model";
  el("tab-sessions").hidden = !sessions;
  el("tab-stats").hidden = !stats;
  el("tab-model").hidden = !model;
  for (const [id, active] of [
    ["tab-sessions-btn", sessions],
    ["tab-stats-btn", stats],
    ["tab-model-btn", model],
  ]) {
    el(id).classList.toggle("active", active);
    el(id).setAttribute("aria-selected", String(active));
  }
  document.body.classList.toggle("model-ledger-active", model);
  if (model) {
    if (previous !== "model") {
      state.savedSubtitle = el("subtitle").textContent;
      state.savedSubtitleTitle = el("subtitle").title;
    }
    el("subtitle").textContent = MODEL_TAB_SUBTITLE;
    el("subtitle").title = "模型账本";
    return;
  }
  if (previous === "model") {
    el("subtitle").textContent = state.savedSubtitle || "";
    el("subtitle").title = state.savedSubtitleTitle || "";
  }
  if (stats) loadStats();
}

function setBasis(nextBasis) {
  const normalized = nextBasis === "list" ? "list" : "official";
  if (state.basis === normalized) return;
  state.basis = normalized;
  syncBasisUI(normalized, (state.stats && state.stats.peak) || (state.data && state.data.summary && state.data.summary.peak));
  if (state.tab === "sessions") {
    load(state.cid);
    if (state.stats) loadStats();
  } else if (state.tab !== "model") {
    loadStats();
    if (state.data) load(state.cid);
  }
}

function syncTimer() {
  if (state.timer) {
    clearInterval(state.timer);
    state.timer = null;
  }
  if (el("auto").checked) {
    state.timer = setInterval(() => {
      if (document.hidden) return;
      if (state.tab === "model") return;
      if (state.tab === "sessions") load(state.cid);
      else loadStats();
    }, 15000);
  }
}

/* ---------------------------------------------------------------- 事件绑定 */

el("refresh").addEventListener("click", () => {
  if (state.tab === "sessions") load(state.cid);
  else loadStats();
});
el("auto").addEventListener("change", syncTimer);
el("search").addEventListener("input", (event) => {
  state.query = event.target.value;
  if (state.data) renderList();
});
el("tab-sessions-btn").addEventListener("click", () => switchTab("sessions"));
el("tab-stats-btn").addEventListener("click", () => switchTab("stats"));
el("tab-model-btn").addEventListener("click", () => switchTab("model"));
el("basis-official").addEventListener("click", () => setBasis("official"));
el("basis-list").addEventListener("click", () => setBasis("list"));


document.querySelectorAll("#range-group .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
});

const onDateChange = () => {
  const s = el("date-start").value;
  const e = el("date-end").value;
  if (s || e) applyCustomDateRange(s, e);
};
el("date-start").addEventListener("change", onDateChange);
el("date-end").addEventListener("change", onDateChange);

document.querySelectorAll("[data-metric]").forEach((btn) => {
  btn.addEventListener("click", () => syncMetricUI(btn.dataset.metric));
});

el("export").addEventListener("click", exportCsv);

document.title = "大肥鱼账本";

if (!bridge) {
  el("empty").textContent = "页面桥接没有加载成功，请从 AstrBot 面板重新打开这个页面。";
} else {
  try {
    await bridge.ready();
  } catch (error) {
    console.warn("bridge.ready failed", error);
  }
  await load();
}
