const bridge = window.AstrBotPluginView;
const modelLedgerHost = document.getElementById("model-ledger-root");
const modelLedgerTemplate = document.getElementById("model-ledger-template");
let modelLedgerRoot = document;
if (modelLedgerHost && modelLedgerTemplate) {
  const shadow = modelLedgerHost.attachShadow({ mode: "open" });
  shadow.appendChild(modelLedgerTemplate.content.cloneNode(true));
  modelLedgerRoot = shadow;
} else {
  console.warn("model ledger mount point is missing");
}
const el = (id) => modelLedgerRoot.getElementById(id);

const PALETTE = [
  "#4f7cff",
  "#1f9d6c",
  "#d98a1f",
  "#8b5cf6",
  "#e04f5f",
  "#0ea5e9",
  "#a16207",
  "#64748b",
  "#db2777",
  "#14b8a6",
  "#7c3aed",
  "#ca8a04",
];

const state = {
  preset: "7d",
  basis: "",
  tab: "compare",
  overview: null,
  compare: null,
  trend: null,
  registry: null,
  catalog: null,
  candidates: null,
  sources: null,
  detailKey: null,
  detailPage: 0,
  detailLimit: 50,
  detail: null,
  sort: "requests",
  trendCurrency: "",
  busy: 0,
  syncTimer: null,
  sourceOptions: [],
};

/* ------------------------------------------------------------ 工具 */

function esc(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

function num(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

function fmtTokens(value) {
  if (value == null) return "—";
  const n = num(value);
  if (n >= 1e6) return `${(n / 1e6).toFixed(2).replace(/\.?0+$/, "")}M`;
  if (n >= 1e4) return `${(n / 1e3).toFixed(1).replace(/\.?0+$/, "")}K`;
  return String(Math.round(n));
}

function money(amount, currency) {
  if (amount == null) return "—";
  const symbols = { CNY: "¥", USD: "$", EUR: "€", JPY: "JP¥", HKD: "HK$", GBP: "£" };
  const symbol = symbols[currency] || (currency ? `${currency} ` : "");
  const value = num(amount);
  if (value <= 0) return `${symbol}0`;
  if (value < 0.01) return `${symbol}${value.toFixed(4)}`;
  if (value < 1) return `${symbol}${Number(value.toFixed(3))}`;
  return `${symbol}${value.toFixed(2)}`;
}

function fmtRate(value) {
  if (value == null) return "—";
  return `${num(value).toFixed(1)}%`;
}

function fmtSeconds(value) {
  if (!value) return "—";
  const v = num(value);
  if (v < 60) return `${v.toFixed(1)}s`;
  const minutes = Math.floor(v / 60);
  return `${minutes}m${Math.round(v % 60)}s`;
}

function fmtTime(value) {
  if (!value) return "—";
  return String(value).replace(/^(\d{4})-/, "").replace(/:00$/, "");
}

function todayISO(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function paintMoney(costs, display) {
  const entries = Object.entries(costs || {}).filter(([, value]) => num(value) > 0);
  if (!entries.length) return money(0, display ? display.currency : "CNY");
  const main = entries.map(([currency, value]) => money(value, currency)).join(" + ");
  if (display && (entries.length > 1 || entries[0][0] !== display.currency)) {
    return `${main} ≈ ${money(display.amount, display.currency)}`;
  }
  return main;
}

function statusBadge(row) {
  const labels = {
    manual: "手工价",
    official: "官方价",
    default: "默认价估算",
    unpriced: "待计价",
    unidentified: "未识别",
  };
  const registry = {
    matched_official: "",
    matched_alias: "别名",
    needs_review: "渠道待确认",
    third_party_reference: "第三方参考",
    no_public_price: "无公开官方价",
    ambiguous_model: "模型歧义",
    sync_stale: "可能过期",
    manual: "",
    default: "",
    unidentified: "",
  };
  let label = labels[row.price_status] || row.price_status || "—";
  if (row.price_status === "unpriced" || row.price_status === "unidentified") {
    const extra = registry[row.registry];
    if (extra) label += `·${extra}`;
  }
  let cls = "badge";
  if (row.price_status === "official" || row.price_status === "manual") cls += " ok";
  else if (row.price_status === "unidentified") cls += " err";
  else cls += " warn";
  if (row.locked) label += " · 锁定";
  if (row.stale) label += " · 可能过期";
  return `<span class="${cls}">${esc(label)}</span>`;
}

/* ------------------------------------------------------------ API */

async function apiGet(path, params) {
  const raw = await bridge.apiGet(path, params || {});
  if (raw && typeof raw === "object" && raw.status === "error" && raw.message) {
    throw new Error(raw.message);
  }
  if (raw && typeof raw === "object" && raw.status === "ok" && raw.data !== undefined) {
    return raw.data;
  }
  return raw;
}

async function apiPost(path, body) {
  const raw = await bridge.apiPost(path, body || {});
  if (raw && typeof raw === "object" && raw.status === "error" && raw.message) {
    throw new Error(raw.message);
  }
  if (raw && typeof raw === "object" && raw.status === "ok" && raw.data !== undefined) {
    return raw.data;
  }
  return raw;
}

function showError(error) {
  const box = el("error");
  if (!error) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = `读取失败：${(error && error.message) || error}`;
}

function setBusy(delta) {
  state.busy = Math.max(0, state.busy + delta);
  const button = el("refresh");
  if (button) button.disabled = state.busy > 0;
}

/* ------------------------------------------------------------ 时间范围 */

function applyPreset(preset) {
  state.preset = preset;
  const today = todayISO();
  let start = today;
  let end = today;
  if (preset === "yesterday") {
    start = end = todayISO(-1);
  } else if (preset === "7d") {
    start = todayISO(-6);
  } else if (preset === "30d") {
    start = todayISO(-29);
  } else if (preset === "custom") {
    return;
  }
  el("start-date").value = start;
  el("end-date").value = end;
  modelLedgerRoot.querySelectorAll("#range-presets .seg-btn").forEach((button) => {
    button.classList.toggle("active", button.dataset.preset === preset);
  });
}

function currentRange() {
  let start = el("start-date").value || todayISO();
  let end = el("end-date").value || todayISO();
  if (start > end) [start, end] = [end, start];
  return { start, end };
}

/* ------------------------------------------------------------ 卡片 */

function card(label, value, sub, extraClass) {
  return `
    <div class="card">
      <div class="card-label">${label}</div>
      <div class="card-value ${extraClass || ""}">${value}</div>
      <div class="card-sub">${sub || ""}</div>
    </div>`;
}

function renderCards() {
  const o = state.overview;
  if (!o) return;
  const t = o.totals || {};
  const periods = o.periods || {};
  const catalog = o.catalog || {};
  const periodLine = ["today", "week", "month"]
    .map((key) => {
      const item = periods[key] || {};
      return `${({ today: "今日", week: "本周", month: "本月" })[key]} ${paintMoney(item.costs, item.display)}`;
    })
    .join(" · ");
  const tokens = num(t.miss) + num(t.hit) + num(t.out);
  const unpriced = num(t.unpriced_requests);
  const latency = t.latency || {};
  const catalogLine = [
    catalog.generated_at ? `生成于 ${fmtTime(catalog.generated_at)}` : "",
    catalog.last_sync_at ? `同步于 ${fmtTime(catalog.last_sync_at)}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const html = [
    card(
      "已计价费用",
      esc(paintMoney(t.costs, t.display)),
      `${periodLine}<br />${t.display ? "已按配置汇率折算为 " + esc(t.display.currency) : Object.keys(t.costs || {}).length > 1 ? "多币种分开汇总，未配置汇率" : "按请求发生时的价格估算"}`,
      "small"
    ),
    card(
      "请求数",
      `${num(t.requests)}`,
      `成功 ${Math.max(0, num(t.requests) - num(t.fail))} · 失败 ${num(t.fail)}`,
    ),
    card("缓存命中率", `${fmtRate(t.cache_rate)}`, `命中 ${fmtTokens(t.hit)} / 输入 ${fmtTokens(num(t.miss) + num(t.hit))}`),
    card(
      "Token",
      fmtTokens(tokens),
      `未命中输入 ${fmtTokens(t.miss)} · 命中输入 ${fmtTokens(t.hit)} · 输出 ${fmtTokens(t.out)}`
    ),
    card(
      "模型数",
      `${num(t.models)}`,
      `已计价 ${num(t.priced_models)} · 待计价 ${num(t.unpriced_models)}`,
      "small"
    ),
    card(
      "未计价请求",
      `${unpriced}`,
      `未识别模型 ${num(t.unidentified_requests)} 次；未计价不计入费用`,
      unpriced > 0 ? "small" : "small"
    ),
    card(
      "识别覆盖率",
      `${fmtRate(t.identification_coverage)}`,
      `自动计价覆盖率 ${fmtRate(t.auto_pricing_coverage)}（官方已匹配 ${num(t.official_matched)} 次，已自动计价 ${num(t.auto_priced)} 次）`,
      "small"
    ),
    card(
      "平均延迟",
      fmtSeconds(latency.avg),
      `P50 ${fmtSeconds(latency.p50)} · P95 ${fmtSeconds(latency.p95)}`,
      "small"
    ),
    card(
      "价格目录",
      esc(catalog.catalog_version || "—"),
      `${esc(catalogLine || "还没有本地目录记录")} · 待确认 ${num(catalog.candidates)} · 待补价 ${num(catalog.pending_models)}`,
      "small"
    ),
  ].join("");

  el("cards").innerHTML = html;
  el("catalog-pill").hidden = false;
  el("catalog-pill").textContent = `价格目录 ${catalog.catalog_version || "—"} · ${o.basis === "list" ? "原价口径" : "官方峰谷口径"}`;
  el("footnote").textContent = `范围 ${o.range?.start || "—"} 至 ${o.range?.end || "—"} · 已识别 ${num(t.identified)}/${num(t.requests)} 次 · 第三方参考 ${num(t.third_party_reference)} 次`;
}

/* ------------------------------------------------------------ 模型对比 */

function sortedRows(rows) {
  const clone = [...(rows || [])];
  const key = state.sort;
  if (key === "cost") clone.sort((a, b) => num(b.share) - num(a.share) || num(b.requests) - num(a.requests));
  else if (key === "tokens") clone.sort((a, b) => num(b.ctx) + num(b.out) - (num(a.ctx) + num(a.out)));
  else if (key === "latency") clone.sort((a, b) => num(b.p95_seconds) - num(a.p95_seconds));
  else if (key === "last") clone.sort((a, b) => String(b.last_at || "").localeCompare(String(a.last_at || "")));
  else clone.sort((a, b) => num(b.requests) - num(a.requests) || String(a.model).localeCompare(String(b.model)));
  return clone;
}

function renderCompare() {
  const data = state.compare;
  const body = el("compare-body");
  if (!data) return;
  const rows = sortedRows(data.rows);
  const empty = el("compare-empty");
  empty.hidden = rows.length > 0;
  body.innerHTML = rows
    .map((row) => {
      const selected = state.detailKey && state.detailKey.provider_id === row.provider_id && state.detailKey.model === row.model;
      const costHtml = row.primary_cost != null
        ? money(row.primary_cost, row.primary_currency)
        : `<span class="muted">待计价</span>`;
      const share = row.primary_cost != null ? `${num(row.share).toFixed(1)}%` : "—";
      const avg = row.avg_cost != null ? money(row.avg_cost, row.primary_currency) : "—";
      return `
        <tr class="clickable ${selected ? "selected" : ""}" data-provider="${esc(row.provider_id)}" data-model="${esc(row.model)}">
          <td class="model-cell">
            <div class="model-name">${esc(row.model || "（未识别）")}</div>
            <div class="channel-name">${esc(row.provider_id || "无渠道")}${row.billing_model && row.billing_model !== row.model ? ` → ${esc(row.billing_model)}` : ""}</div>
          </td>
          <td class="num">${num(row.requests)}<div class="channel-name">${num(row.fail) ? `失败 ${num(row.fail)}` : "全部成功"}</div></td>
          <td class="num">${fmtTokens(row.miss)}<div class="channel-name">命中 ${fmtTokens(row.hit)}</div></td>
          <td class="num">${fmtTokens(row.out)}</td>
          <td class="num">${fmtRate(row.cache_rate)}</td>
          <td class="num">${costHtml}</td>
          <td class="num">${share}</td>
          <td class="num">${avg}</td>
          <td class="num">${row.avg_seconds ? fmtSeconds(row.avg_seconds) : "—"}<div class="channel-name">P95 ${row.p95_seconds ? fmtSeconds(row.p95_seconds) : "—"}</div></td>
          <td>${fmtTime(row.last_at)}</td>
          <td>${statusBadge(row)}</td>
        </tr>`;
    })
    .join("");

  el("compare-table").querySelectorAll("tbody tr").forEach((tr) => {
    tr.addEventListener("click", () => {
      state.detailKey = { provider_id: tr.dataset.provider, model: tr.dataset.model };
      state.detailPage = 0;
      loadDetail();
      renderCompare();
    });
  });
}

/* ------------------------------------------------------------ 明细 */

async function loadDetail() {
  if (!state.detailKey) return;
  const { provider_id, model } = state.detailKey;
  const { start, end } = currentRange();
  const params = {
    provider_id,
    model,
    start,
    end,
    limit: state.detailLimit,
    offset: state.detailPage * state.detailLimit,
  };
  if (state.basis) params.basis = state.basis;
  try {
    const data = await apiGet("models/detail", params);
    state.detail = data;
    renderDetail();
    el("detail-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    showError(error);
  }
}

function renderDetail() {
  const data = state.detail;
  const panel = el("detail-panel");
  if (!data || !state.detailKey) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  el("detail-title").textContent = `请求明细 · ${data.model}`;
  const from = data.total ? data.offset + 1 : 0;
  const to = Math.min(data.total, data.offset + data.rows.length);
  el("detail-page").textContent = `${from}–${to} / 共 ${data.total} 条`;
  el("detail-prev").disabled = data.offset <= 0;
  el("detail-next").disabled = data.offset + data.rows.length >= data.total;
  const first = data.rows && data.rows[0];
  el("detail-sub").textContent = first
    ? `渠道 ${first.provider_id || "—"} · 计费模型 ${first.billing_model || "—"} · ${statusBadge({
        price_status: first.price_status,
        registry: first.registry,
        locked: first.locked,
        stale: first.stale,
      }).replace(/<[^>]+>/g, "")}${first.note ? ` · ${first.note}` : ""}`
    : "这个时间范围里没有匹配的请求。";
  el("detail-body").innerHTML = (data.rows || [])
    .map((row) => `
      <tr>
        <td>${fmtTime(row.at)}</td>
        <td class="num">${fmtTokens(row.miss)} / ${fmtTokens(row.hit)}</td>
        <td class="num">${fmtTokens(row.out)}</td>
        <td class="num">${fmtRate(row.rate)}</td>
        <td class="num">${row.cost != null ? money(row.cost, row.currency) : `<span class="muted">待计价</span>`}</td>
        <td>${esc(row.tier || "—")}${row.factor && row.factor !== 1 ? ` ×${num(row.factor).toFixed(2)}` : ""}</td>
        <td>${esc(row.status || "")}${row.seconds ? ` · ${fmtSeconds(row.seconds)}` : ""}</td>
        <td>${row.source_url ? `<a href="${esc(row.source_url)}" target="_blank" rel="noopener">${esc(row.source || "官方")}</a>` : esc(row.source || "—")}</td>
      </tr>`)
    .join("");
}

/* ------------------------------------------------------------ 趋势 */

function renderTrend() {
  const data = state.trend;
  if (!data) return;
  const currencies = new Set();
  for (const day of data.days || []) {
    for (const currency of Object.keys(day.currencies || {})) currencies.add(currency);
  }
  const list = [...currencies].sort();
  if (!list.includes(state.trendCurrency)) {
    state.trendCurrency = list.includes("CNY") ? "CNY" : list[0] || "";
  }
  el("trend-currencies").innerHTML = list
    .map((currency) => `<button type="button" class="chip ${currency === state.trendCurrency ? "active" : ""}" data-currency="${esc(currency)}">${esc(currency)}</button>`)
    .join("");
  el("trend-currencies").querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.trendCurrency = chip.dataset.currency;
      renderTrend();
    });
  });

  const currency = state.trendCurrency;
  const days = data.days || [];
  const totals = days.map((day) => num(((day.currencies || {})[currency] || {}).total));
  const max = Math.max(0, ...totals);
  const models = (data.models || []).filter((model) => model.currency === currency);
  const colors = {};
  models.forEach((model, index) => {
    colors[model.key] = PALETTE[index % PALETTE.length];
  });
  const labels = {};
  for (const model of data.models || []) labels[model.key] = model.model;

  const chart = el("trend-chart");
  chart.style.display = max > 0 ? "" : "none";
  chart.innerHTML = days
    .map((day, index) => {
      const entry = (day.currencies || {})[currency] || { total: 0, models: {} };
      const total = num(entry.total);
      const stackHeight = max > 0 ? (total / max) * 100 : 0;
      const segments = Object.entries(entry.models || {})
        .sort((a, b) => num(b[1]) - num(a[1]))
        .map(([key, value]) => {
          const pct = total > 0 ? (num(value) / total) * 100 : 0;
          return `<div class="trend-seg" style="height:${pct}%;background:${colors[key] || "#94a3b8"}" title="${esc(labels[key] || key)} ${esc(money(value, currency))}"></div>`;
        })
        .join("");
      const tip = `${day.date} · ${money(total, currency)} · ${num(day.requests)} 次请求`;
      return `
        <div class="trend-col" title="${esc(tip)}">
          <div class="trend-stack" style="height:${stackHeight}%">${segments}</div>
          <div class="trend-label">${esc(day.date.slice(5))}</div>
        </div>`;
    })
    .join("");
  el("trend-empty").hidden = max > 0 || days.length === 0;

  const usedKeys = new Set();
  for (const day of days) {
    for (const key of Object.keys(((day.currencies || {})[currency] || {}).models || {})) usedKeys.add(key);
  }
  const legend = [...usedKeys]
    .map((key) => ({ key, label: labels[key] || key }))
    .sort((a, b) => a.label.localeCompare(b.label));
  el("trend-legend").innerHTML = legend.length
    ? legend
        .map((item) => `<span class="legend-item"><span class="swatch" style="background:${colors[item.key] || "#94a3b8"}"></span>${esc(item.label)}</span>`)
        .join("")
    : "";
}

/* ------------------------------------------------------------ 价格中心 */

function priceCell(prices, item, currency) {
  const tiers = (prices || {})[item] || {};
  const parts = Object.entries(tiers).map(([tier, value]) => `${tier === "standard" ? "" : `${tier} `}${value}`);
  if (!parts.length) return "—";
  return `${parts.join(" / ")} <span class="muted">${esc(currency || "")}</span>`;
}

function renderSources() {
  const data = state.sources;
  if (!data) return;
  const providers = data.providers || [];
  el("sync-summary").textContent = data.last_run_at ? `上次运行 ${fmtTime(data.last_run_at)}` : "还没有运行过同步";
  el("sources-list").innerHTML = providers
    .map((provider) => {
      const status = provider.status || {};
      let mark = "还没同步";
      if (status.ok === true) mark = "正常";
      else if (status.ok === false) mark = "失败";
      if (status.unchanged) mark += "（内容未变）";
      if (status.paused) mark += " · 已暂停自动同步";
      return `
        <div class="source-card">
          <div class="source-head">
            <span class="source-name">${esc(provider.display_name || provider.provider)}${provider.enabled ? "" : "（未启用）"}</span>
            <span class="badge ${status.ok === true ? "ok" : status.ok === false ? "err" : "warn"}">${esc(mark)}</span>
          </div>
          <div class="muted">适配器 ${esc(provider.adapter || "—")} · ${esc(provider.parser_version || "—")} · ${esc(provider.currency || "")}</div>
          <div class="muted">${esc((provider.pricing_urls || [])[0] || "")}</div>
          <div class="muted">最近成功 ${esc(status.last_success_at || "—")}</div>
          ${status.last_error ? `<div class="muted">错误：${esc(status.last_error)}</div>` : ""}
        </div>`;
    })
    .join("") || `<p class="empty">没有配置官方来源。</p>`;
  state.sourceOptions = providers.map((provider) => provider.provider);
}

function renderCandidates() {
  const data = state.candidates;
  const box = el("candidates-list");
  if (!data) return;
  const items = data.items || [];
  el("candidates-count").textContent = items.length ? `${items.length} 条待确认` : "";
  box.innerHTML = items.length
    ? items
        .map((item) => {
          const changes = (item.changes || []).map((change) => {
            const pct = change.pct != null ? ` (${change.pct > 0 ? "+" : ""}${num(change.pct).toFixed(1)}%)` : "";
            const cls = change.pct > 0 ? "up" : change.pct < 0 ? "down" : "";
            return `<li class="${cls}">${esc(change.item)}${change.tier ? `.${esc(change.tier)}` : ""}: ${esc(change.old)} → ${esc(change.new)}${esc(pct)}</li>`;
          });
          return `
            <div class="candidate">
              <div class="candidate-head">
                <span class="candidate-title">#${item.id} ${item.kind === "new_model" ? "新模型" : "调价"} · ${esc(item.provider)}:${esc(item.model)} ${item.large_change ? "⚠ 变化较大" : ""}</span>
                <span class="badge ${item.large_change ? "warn" : ""}">来源 ${esc(item.source_url || "官方")}</span>
              </div>
              ${changes.length ? `<ul class="change-list">${changes.join("")}</ul>` : "<div class=\"muted\">新模型（目录里没有这条价格）</div>"}
              <div class="candidate-actions">
                <button class="btn sm primary" type="button" data-apply="${item.id}">应用</button>
                <button class="btn sm" type="button" data-ignore="${item.id}">忽略本次</button>
              </div>
            </div>`;
        })
        .join("")
    : `<p class="empty">没有待确认的变更。</p>`;
  box.querySelectorAll("[data-apply]").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await apiPost("prices/apply", { id: Number(button.dataset.apply) });
        await loadPriceData();
        await loadRangeData();
      } catch (error) {
        showError(error);
      }
    });
  });
  box.querySelectorAll("[data-ignore]").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await apiPost("prices/ignore", { id: Number(button.dataset.ignore) });
        await loadPriceData();
      } catch (error) {
        showError(error);
      }
    });
  });
}

function renderManual() {
  const data = state.catalog;
  if (!data) return;
  const items = data.manual || [];
  el("manual-body").innerHTML = items.length
    ? items
        .map((item) => {
          const prices = item.prices || {};
          const miss = (prices.input_miss || {}).standard ?? Object.values(prices.input_miss || {})[0];
          const hit = (prices.input_hit || {}).standard ?? Object.values(prices.input_hit || {})[0] ?? "—";
          const out = (prices.output || {}).standard ?? Object.values(prices.output || {})[0];
          return `
            <tr>
              <td class="mono">${esc(item.id)}</td>
              <td>${esc(item.model || "")}</td>
              <td>${esc(item.currency || "")}</td>
              <td class="num">${esc(miss ?? "—")} / ${esc(hit)}</td>
              <td class="num">${esc(out ?? "—")}</td>
              <td>${esc(item.source || "")}</td>
              <td><span class="badge ${item.locked ? "ok lock" : ""}">${item.locked ? "已锁定" : "未锁定"}</span></td>
              <td>
                <button class="btn sm" type="button" data-toggle="${esc(item.id)}" data-lock="${item.locked ? "0" : "1"}">${item.locked ? "解锁" : "锁定"}</button>
                <button class="btn sm danger" type="button" data-remove="${esc(item.id)}">删除</button>
              </td>
            </tr>`;
        })
        .join("")
    : `<tr><td colspan="8" class="empty">还没有价格中心里的手工价。</td></tr>`;
  el("manual-body").querySelectorAll("[data-toggle]").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await apiPost("prices/lock", {
          action: button.dataset.lock === "1" ? "lock" : "unlock",
          key: button.dataset.toggle,
        });
        await loadPriceData();
      } catch (error) {
        showError(error);
      }
    });
  });
  el("manual-body").querySelectorAll("[data-remove]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!window.confirm(`删除手工价 ${button.dataset.remove}？`)) return;
      button.disabled = true;
      try {
        await apiPost("prices/lock", { action: "clear", key: button.dataset.remove });
        await loadPriceData();
      } catch (error) {
        showError(error);
      }
    });
  });
}

function renderCatalog() {
  const data = state.catalog;
  if (!data) return;
  const entries = data.entries || [];
  const meta = data.meta || {};
  el("catalog-summary").textContent = `版本 ${meta.catalog_version || "—"} · ${entries.length} 个模型 · ${meta.providers_total || 0} 家厂商`;
  el("catalog-body").innerHTML = entries
    .map((entry) => {
      const peakRule = entry.peak_rule && entry.peak_rule.windows
        ? `${(entry.peak_rule.windows || []).map((window) => window.join("-")).join(", ")} ${entry.peak_rule.timezone || ""}`
        : "—";
      const status = entry.status === "possibly_offline" ? `<span class="badge warn">可能下线</span>` : `<span class="badge ok">有效</span>`;
      return `
        <tr>
          <td>${esc(entry.provider)}</td>
          <td>
            <div class="model-name">${esc(entry.model)}</div>
            <div class="channel-name">${esc(entry.display_name || "")}${entry.aliases && entry.aliases.length ? ` · 别名 ${esc(entry.aliases.join(", "))}` : ""}</div>
          </td>
          <td>${esc(entry.currency)}</td>
          <td class="num">
            ${priceCell(entry.prices, "input_miss", entry.currency)}<div class="channel-name">命中 ${priceCell(entry.prices, "input_hit", entry.currency)}</div>
            ${entry.next_prices ? `<div class="channel-name">${esc((entry.effective_at || "").slice(0, 10))} 起：${priceCell(entry.next_prices, "input_miss", entry.currency)}</div>` : ""}
          </td>
          <td class="num">${priceCell(entry.prices, "output", entry.currency)}</td>
          <td>${esc(peakRule)}</td>
          <td>${entry.source_url ? `<a href="${esc(entry.source_url)}" target="_blank" rel="noopener">${esc(entry.source_type || "官方")}</a>` : "—"}<div class="channel-name">${esc(entry.fetched_at || "")}</div></td>
          <td>${status}${entry.locked ? ' <span class="badge lock">锁定</span>' : ""}</td>
        </tr>`;
    })
    .join("") || `<tr><td colspan="8" class="empty">价格目录为空。</td></tr>`;
}

function renderVersions() {
  const data = state.catalog;
  if (!data) return;
  const versions = data.versions || [];
  el("versions-count").textContent = versions.length ? `（${versions.length} 个版本）` : "";
  el("versions-list").innerHTML = versions.length
    ? versions
        .map((version) => `
          <div class="version-row">
            <span>${esc(version.version)}${version.is_current ? " · 当前" : ""} <span class="muted">${esc(version.generated_at || "")} · ${esc(version.reason || "")}</span></span>
            ${version.is_current ? "" : `<button class="btn sm" type="button" data-rollback="${esc(version.version)}">回滚到此版本</button>`}
          </div>`)
        .join("")
    : `<p class="empty">还没有发布过本地版本。</p>`;
  el("versions-list").querySelectorAll("[data-rollback]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!window.confirm(`把价格目录回滚到 ${button.dataset.rollback}？手工价不受影响。`)) return;
      button.disabled = true;
      try {
        await apiPost("prices/rollback", { version: button.dataset.rollback });
        await loadPriceData();
        await loadRangeData();
      } catch (error) {
        showError(error);
      }
    });
  });
}

async function loadPriceData() {
  try {
    const [catalog, candidates, sources] = await Promise.all([
      apiGet("prices/catalog", {}),
      apiGet("prices/candidates", {}),
      apiGet("prices/sources", {}),
    ]);
    state.catalog = catalog;
    state.candidates = candidates;
    state.sources = sources;
    renderSources();
    renderCandidates();
    renderManual();
    renderCatalog();
    renderVersions();
  } catch (error) {
    showError(error);
  }
}

async function startSync() {
  const button = el("sync-button");
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const before = state.sources && state.sources.last_run_at;
    await apiPost("prices/sync", {});
    const started = Date.now();
    const timer = setInterval(async () => {
      try {
        const sources = await apiGet("prices/sources", {});
        state.sources = sources;
        if (sources.last_run_at && sources.last_run_at !== before) {
          clearInterval(timer);
          button.disabled = false;
          button.textContent = "立即同步";
          await loadPriceData();
          await loadRangeData();
        } else if (Date.now() - started > 90000) {
          clearInterval(timer);
          button.disabled = false;
          button.textContent = "立即同步";
          showError(new Error("同步还在进行，稍后点刷新查看结果"));
        }
      } catch (error) {
        clearInterval(timer);
        button.disabled = false;
        button.textContent = "立即同步";
        showError(error);
      }
    }, 2000);
  } catch (error) {
    button.disabled = false;
    button.textContent = "立即同步";
    showError(error);
  }
}

/* ------------------------------------------------------------ 来源与识别 */

function renderRegistry() {
  const data = state.registry;
  if (!data) return;
  const overview = state.overview;
  if (overview) {
    const totals = overview.totals || {};
    el("registry-summary").textContent = `识别覆盖率 ${fmtRate(totals.identification_coverage)} · 自动计价覆盖率 ${fmtRate(totals.auto_pricing_coverage)} · 已出现 ${num(totals.models)} 个模型`;
  }
  const rows = data.rows || [];
  el("registry-body").innerHTML = rows.length
    ? rows
        .map((row) => {
          const channel = row.channel || {};
          return `
            <tr>
              <td class="model-cell"><div class="model-name">${esc(row.model || "（未识别）")}</div></td>
              <td>
                <div class="channel-name">${esc(row.provider_id || "—")}</div>
                <div class="channel-name">${esc(channel.host || "")} · ${channel.official ? "官方" : channel.known ? "第三方" : "渠道未知"}</div>
              </td>
              <td>${esc(row.billing_model || "—")}</td>
              <td>${statusBadge(row)}</td>
              <td class="num">${num(row.requests)}</td>
              <td class="muted">${esc(row.note || "")}</td>
              <td>${row.price_status !== "official" && row.reference ? `<button class="btn sm" type="button" data-adopt="${esc(row.provider_id)}|${esc(row.model)}">按官方参考价估算</button>` : "—"}</td>
            </tr>`;
        })
        .join("")
    : `<tr><td colspan="7" class="empty">还没有出现过的模型。</td></tr>`;
  el("registry-body").querySelectorAll("[data-adopt]").forEach((button) => {
    button.addEventListener("click", async () => {
      const separator = button.dataset.adopt.indexOf("|");
      const providerId = button.dataset.adopt.slice(0, separator);
      const model = button.dataset.adopt.slice(separator + 1);
      const row = (data.rows || []).find((item) => item.provider_id === providerId && item.model === model);
      if (!row || !row.reference) return;
      if (!window.confirm(`按 ${row.reference.vendor} 官方参考价给 ${model} 建一条手工价（第三方渠道只作估算，不自动生效）？`)) return;
      button.disabled = true;
      try {
        await apiPost("prices/lock", {
          action: "set",
          model,
          provider_id: providerId,
          currency: row.reference.currency,
          prices: row.reference.prices,
          locked: false,
          note: `按 ${row.reference.vendor} 官方参考价估算（第三方渠道）`,
        });
        await loadRegistryData();
        await loadRangeData();
        await loadPriceData();
      } catch (error) {
        showError(error);
        button.disabled = false;
      }
    });
  });
  const pending = data.pending || [];
  el("pending-body").innerHTML = pending.length
    ? pending
        .map((item) => `
          <tr>
            <td>${esc(item.model_raw || "")}</td>
            <td>${esc(item.provider_hint || "—")}</td>
            <td>${esc(item.base_url_host || "—")}</td>
            <td>${fmtTime(item.first_seen_at)}</td>
            <td>${esc(item.status || "")}</td>
            <td class="num">${num(item.attempts)}</td>
          </tr>`)
        .join("")
    : `<tr><td colspan="6" class="empty">补价队列为空。</td></tr>`;
}

async function loadRegistryData() {
  try {
    const { start, end } = currentRange();
    const params = { start, end };
    if (state.basis) params.basis = state.basis;
    state.registry = await apiGet("models/registry", params);
    renderRegistry();
  } catch (error) {
    showError(error);
  }
}

/* ------------------------------------------------------------ 主加载 */

async function loadRangeData() {
  if (!bridge) return;
  const { start, end } = currentRange();
  const params = { start, end };
  if (state.basis) params.basis = state.basis;
  setBusy(1);
  try {
    const [overview, compare, trend] = await Promise.all([
      apiGet("models/overview", params),
      apiGet("models/compare", params),
      apiGet("models/trend", params),
    ]);
    state.overview = overview;
    state.compare = compare;
    state.trend = trend;
    showError(null);
    renderCards();
    renderCompare();
    renderTrend();
    if (state.detailKey) await loadDetail();
    if (state.tab === "registry") await loadRegistryData();
  } catch (error) {
    showError(error);
  } finally {
    setBusy(-1);
  }
}

function switchTab(tab) {
  state.tab = tab;
  modelLedgerRoot.querySelectorAll("#tabs .tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  for (const name of ["compare", "trend", "prices", "registry"]) {
    const panel = el(`tab-${name}`);
    if (panel) panel.hidden = name !== tab;
  }
  if (tab === "prices") loadPriceData();
  if (tab === "registry") loadRegistryData();
}

/* ------------------------------------------------------------ 下载 / 上传 */

function downloadBlob(content, type, filename) {
  const blob = content instanceof Blob ? content : new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function exportCsv(params, filename) {
  try {
    setBusy(1);
    const raw = await bridge.apiGet("models/export", params);
    const text = typeof raw === "string" ? raw : raw && raw.data;
    downloadBlob(text || "", "text/csv;charset=utf-8", filename);
  } catch (error) {
    showError(error);
  } finally {
    setBusy(-1);
  }
}

async function exportPrices() {
  try {
    const data = await apiGet("prices/export", {});
    downloadBlob(JSON.stringify(data, null, 2), "application/json", "model_ledger_prices.json");
  } catch (error) {
    showError(error);
  }
}

async function importPrices(file) {
  try {
    const text = await file.text();
    const parsed = JSON.parse(text);
    const entries = Array.isArray(parsed) ? parsed : parsed.entries || parsed.manual || [];
    const result = await apiPost("prices/import", { entries });
    window.alert(`已导入 ${result.imported || 0} 条价格${result.rejected && result.rejected.length ? `，跳过 ${result.rejected.length} 条` : ""}。`);
    await loadPriceData();
    await loadRangeData();
  } catch (error) {
    showError(error);
  }
}

/* ------------------------------------------------------------ 事件 */

function bindEvents() {
  modelLedgerRoot.querySelectorAll("#range-presets .seg-btn").forEach((button) => {
    button.addEventListener("click", () => {
      applyPreset(button.dataset.preset);
      if (button.dataset.preset !== "custom") loadRangeData();
    });
  });
  for (const id of ["start-date", "end-date"]) {
    el(id).addEventListener("change", () => {
      state.preset = "custom";
      modelLedgerRoot.querySelectorAll("#range-presets .seg-btn").forEach((button) => {
        button.classList.toggle("active", button.dataset.preset === "custom");
      });
      loadRangeData();
    });
  }
  modelLedgerRoot.querySelectorAll("#basis-switch .seg-btn").forEach((button) => {
    button.addEventListener("click", () => {
      state.basis = button.dataset.basis;
      modelLedgerRoot.querySelectorAll("#basis-switch .seg-btn").forEach((item) => {
        item.classList.toggle("active", item === button);
      });
      loadRangeData();
      if (state.tab === "registry") loadRegistryData();
    });
  });
  el("refresh").addEventListener("click", () => {
    loadRangeData();
    if (state.tab === "prices") loadPriceData();
    if (state.tab === "registry") loadRegistryData();
  });
  modelLedgerRoot.querySelectorAll("#tabs .tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });
  el("sort-select").addEventListener("change", (event) => {
    state.sort = event.target.value;
    renderCompare();
  });
  el("detail-close").addEventListener("click", () => {
    state.detailKey = null;
    state.detail = null;
    el("detail-panel").hidden = true;
    renderCompare();
  });
  el("detail-prev").addEventListener("click", () => {
    state.detailPage = Math.max(0, state.detailPage - 1);
    loadDetail();
  });
  el("detail-next").addEventListener("click", () => {
    state.detailPage += 1;
    loadDetail();
  });
  el("export-compare").addEventListener("click", () => {
    const { start, end } = currentRange();
    const params = { start, end, kind: "compare" };
    if (state.basis) params.basis = state.basis;
    exportCsv(params, "model_ledger_compare.csv");
  });
  el("export-detail").addEventListener("click", () => {
    if (!state.detailKey) return;
    const { start, end } = currentRange();
    const params = {
      start,
      end,
      kind: "detail",
      provider_id: state.detailKey.provider_id,
      model: state.detailKey.model,
    };
    if (state.basis) params.basis = state.basis;
    exportCsv(params, "model_ledger_detail.csv");
  });
  el("sync-button").addEventListener("click", startSync);
  el("export-prices").addEventListener("click", exportPrices);
  el("import-file").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) importPrices(file);
    event.target.value = "";
  });
  el("manual-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const model = el("manual-model").value.trim();
    if (!model) return;
    const miss = el("manual-miss").value;
    const hit = el("manual-hit").value;
    const out = el("manual-out").value;
    if (miss === "" || out === "") {
      showError(new Error("请填写输入（未命中）与输出单价"));
      return;
    }
    const prices = {
      input_miss: { standard: Number(miss) },
      output: { standard: Number(out) },
    };
    if (hit !== "") prices.input_hit = { standard: Number(hit) };
    try {
      await apiPost("prices/lock", {
        action: "set",
        model,
        provider_id: el("manual-provider").value.trim(),
        currency: el("manual-currency").value,
        prices,
        locked: el("manual-locked").checked,
        note: el("manual-note").value.trim(),
      });
      el("manual-form").reset();
      await loadPriceData();
      await loadRangeData();
    } catch (error) {
      showError(error);
    }
  });
}

async function main() {
  if (!bridge) {
    el("subtitle").textContent = "没找到 AstrBot 页面桥接，请重新打开「大肥鱼账本」页面。";
    return;
  }
  try {
    await bridge.ready();
  } catch (error) {
    console.warn("bridge.ready failed", error);
  }
  applyPreset("7d");
  bindEvents();
  await loadRangeData();
}

main();
