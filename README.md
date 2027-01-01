<div align="center">
  <img src="./logo.png" alt="大肥鱼账本 Logo" width="128" />
  <h1>大肥鱼账本 · astrbot_plugin_ctx_view</h1>
  <p><strong>AstrBot 4.30+ 上下文用量、缓存命中率与多模型独立计价账本（v1.5.3）</strong></p>
  <p>纯标准库只读 <code>data_v4.db</code> · 聊天命令 + Web 侧边栏面板 + 可独立复用的统计模块</p>
</div>

---

## 核心功能与改进亮点

一套数据，三种入口：

1. **Web 侧边栏面板**：AstrBot 面板左侧 **「扩展功能 → 大肥鱼账本」**（路由 `/plugin-view/astrbot_plugin_ctx_view/context`），主题色自动跟随 AstrBot 亮色 / 暗色模式。
   - **顶部概览**：五块核心卡片展示 **今日 / 本周（自然周，周一至今）/ 本月 / 累计** 花费，以及 **全局缓存命中率**（附缓存命中与谷时折扣省下金额）。
   - **峰谷状态胶囊与口径切换**：独立常驻顶栏，实时显示当前处于谷时还是峰时及距离下次切换的倒计时；支持全局一键切换 **「官方峰谷」/「原价上限」**，会话页与统计页即时联动重算。
   - **可选预算条**：配置日预算或月预算后自动显示进度条，超过 80% 变黄、100% 变红并显示剩余额度。
   - **会话标签**：左栏列出所有会话（按最近活动排序，支持搜索、查看会话累计花费与命中率）；右侧展示上下文 token 与上限占比、缓存命中比例条、这一次花费及最近 10 次请求明细。
   - **统计标签**：默认按 **今天（24 小时）** 展示费用趋势，支持一键切换 **今天 / 昨天 / 近 7 天 / 近 14 天 / 近 30 天**，或通过 **日历选择器** 自定义起止日期；支持切换花费 / 请求数 / 上下文指标，多日模式下点击柱状图可下钻查看当日详情；附模型 / 调用来源（主对话 vs 各插件） / 渠道拆分、24 小时峰谷时段分布、最近 12 条非 `completed` 请求（含平均 / P50 / P95 延迟）、一键导出 CSV 以及 15 秒可选自动刷新。
2. **「模型账本」选项卡**：打开 AstrBot 面板左侧 **「扩展功能 → 大肥鱼账本」**，切换到页内顶部的 **「模型账本」** 选项卡（不再单独占用侧栏入口），按 **渠道 + 模型** 独立计价：
   - **模型对比**：请求数（成功/失败）、输入（未命中/命中）、输出、缓存命中率、费用、费用占比、单次平均费用、平均/P50/P95 延迟、最近调用、价格状态与来源；点击模型行下钻到请求明细；
   - **费用趋势**：按天按模型堆叠柱状图（分币种查看，不把 USD 与 CNY 直接相加）；
   - **价格中心**：官方来源同步状态、待确认的新模型/调价、手工价与锁定、当前目录、版本与回滚、目录导入导出；
   - **来源与识别**：模型 → 渠道主机 → 是否官方 API → 匹配状态 → 价目来源；第三方中转的模型可以一键「按官方参考价估算」（生成一条手工价，必须由用户主动点击）。
3. **聊天命令**：`/上下文`、`/上下文今日`、`/上下文统计`、`/上下文全部`、`/上下文帮助`，纯文本输出，QQ 端展示不走样；命令 `yield` 回复后自动调用 `event.stop_event()` 阻断事件继续传播，避免误触发大模型回复或语音合成插件。1.5.0 新增 `/模型账本`、`/模型价格`、`/模型未计价`、`/模型识别`；1.5.3 起 `/模型价格 节假日` 查看或同步自动维护的中国法定节假日表。
4. **纯标准库脚本复用**：`ctx_core.py` 与 `ctx_stats.py` 不依赖 `astrbot`，可直接 `import` 用于离线分析或自定义脚本。模型账本的核心模块（`pricing/`、`price_book.py`、`model_stats.py`、`model_registry.py`）同样不依赖 `astrbot`，只用标准库。

---

## 多模型账本（v1.5.0）

### 它解决什么问题

以前调用 DeepSeek 以外的模型时，费用仍按全局默认价（DeepSeek 价）计算，无法比较不同模型的真实成本。1.5.0 起：

- 每个实际调用过的模型自动进入账本，`模型 + 渠道` 为计价身份；
- **未配置价格的模型显示「待计价」，不计入总费用**，不再静默套用 DeepSeek 或任何默认价；
- 内置官方价格目录（DeepSeek / Kimi / 智谱 GLM / Google Gemini），并每天检查一次官方定价页；
- 只有 **Base URL 命中官方 API 主机** 的请求才自动套官方价。第三方中转、自建反代、本地部署的同名模型只显示「官方参考价」，默认不自动计价；
- 官方调价默认进入「待确认」，不会覆盖手工价；手工价可以锁定；
- 原始 Token 数据与价格分离：改价格不改历史请求，面板展示「按请求发生时生效的价格」。

> 旧的 `/上下文统计`、`/上下文` 和「大肥鱼账本」页面保持原口径（全局默认单价 / 旧的全局峰谷规则）用于兼容对账，**不会** 随 1.5.0 改成按模型计价；要按模型看费用请用 `/模型账本` 与「大肥鱼账本 → 模型账本」选项卡。

### 价格状态

| 状态 | 触发条件 | 费用处理 |
| --- | --- | --- |
| `manual` 手工价 | 配置 `model_prices`、价格中心手工价、导入的价格快照 | 按手工价；标注「锁定」时不会被同步改动 |
| `official` 官方价 | 官方渠道 + 官方目录精确/别名匹配 | 按官方价（含内置快照与同步确认的价格） |
| `default` 默认价估算 | 只在 `allow_default_price_for_unknown=true` 时出现 | 按 `price_miss/price_hit/price_out` 估算并标注 |
| `unpriced` 待计价 | 没有可用价格 | 只计数，不计入费用 |
| `unidentified` 未识别 | 请求里没有模型名 | 只计数，不计入费用 |

匹配结果（更细的诊断标签）：`matched_official`、`matched_alias`、`needs_review`（渠道无法确认）、`third_party_reference`（第三方渠道有官方参考价）、`no_public_price`、`ambiguous_model`、`sync_stale`（官方页不再列出或上次同步失败）。

覆盖率拆成两个指标，避免用「模型数很多」掩盖错误：

- **识别覆盖率** = 已明确识别厂商和计费模型的请求数 ÷ 全部请求数；
- **自动计价覆盖率** = 官方渠道已自动计价的请求数 ÷ 模型在官方目录里有对应价格的请求数。

### 渠道识别

读取 AstrBot 的 `data/cmd_config.json`：`provider_sources[*].api_base` 的主机名与 `sources.json` 的 `official_hosts` 比对，命中即为官方 API；`provider_id` 通过 `provider[*].provider_source_id` 找到对应 source。找不到配置时不会猜：

- 官方主机 → 自动套该厂商官方目录的价格；
- 第三方/自建主机 → 只给 `reference`（官方参考价），状态 `third_party_reference`；
- 主机未知/找不到配置 → `needs_review`，默认不计价。

### 官方价格目录与同步

**随插件发布的内置快照**（`pricing/builtin_catalog.json`，版本 `2026.12.27.1`，2026-12-27 抓取）：

| 厂商 | 模型 | 币种 | 说明 |
| --- | --- | --- | --- |
| DeepSeek | `deepseek-flash`（别名 `deepseek-v4-flash`、`deepseek-v4.1-flash`、`deepseek-v4-flash-vision-exp`；官方版本 `DeepSeek-V4.1-Flash-1214` 按 Flash 价计费）、`deepseek-v4-pro` | USD | 峰谷价：UTC 周一至周五 01:00–04:00 / 06:00–10:00 为峰时，其余（含周末、中国法定节假日）谷时 |
| Kimi / Moonshot | `kimi-k3.1-pro`、`kimi-k3.1-pro-highspeed`、`kimi-k3`、`kimi-k3.2-flash` | CNY | 含缓存命中与 5min / 1h 缓存写入；`kimi-k3.2-flash` 官方页注明暂未上线 API |
| 智谱 GLM | `glm-5.4`、`glm-5.3`、`glm-5.3-flash`、`glm-5.3-flashx`、`glm-5.2` | CNY | 含缓存命中；缓存存储「限时免费」不入库 |
| Google Gemini | `gemini-3.8-flash`、`gemini-helium`（别名 `gemini-4-helium`）、`gemini-4-hydrogen`、`gemini-4-carbon`（别名 `gemini-4-argon`；Argon 已弃用并路由至 Carbon）、`gemini-4-neon` | USD | `gemini-3.8-flash` 有 2027-01-01 起的 `next_prices` |

**每日同步**：`sources.json` 目前启用 4 个官方来源（DeepSeek、Kimi、智谱、Google），适配器分别是 `vendor_deepseek`、`vendor_kimi`、`generic_document`、`vendor_google`。同步流程：

```text
抓取官方页面（超时/重试/缓存哈希） → 适配器解析 → Schema 与合理性校验
  → 与当前目录比对 → 新模型自动填充 / 调价进候选 → 发布新版本（原子写入）
```

- 抓取串行执行（来源只有 4 个），单源超时默认 15 秒、重试 2 次；带 ETag / Last-Modified / 内容哈希，内容未变不重复解析；
- `urllib` 的超时覆盖不到 DNS 解析，所以每个来源的抓取还套了一层后台线程硬超时（默认 `timeout × (retries+1) + 5` 秒）；某个来源网络不通时只记一次失败，不会拖住整个同步和每日任务；
- 页面结构变化时解析器抛错而不是生成零价格；解析结果全部为 0 也会被拒绝；
- 单源失败不影响其它来源，也不影响旧目录继续计价；
- 同一来源连续失败 3 次自动暂停其自动同步，手动同步成功一次后恢复；
- 官方页面不再列出的模型标记 `possibly_offline`，不删除历史价格；
- 已用模型的调价默认进「待确认」；变化超过 `official_price_change_review_threshold`（默认 10%）的必须手工确认，即使打开 `official_price_auto_apply_updates` 也一样；
- 新模型第一次出现在实际调用中时进入「待补价队列」（`pending_models.json`），当前官方目录匹配不到官方价的也会留在队列里；
- 同步不会主动联系任何厂商 API，只 GET 公开定价页；请求头只有 User-Agent，不携带 AstrBot 的 API Key、会话或用量数据。

`sources.json` 里还登记了 OpenAI、Anthropic、阿里云百炼、xAI、MiniMax、火山引擎、Mistral；这些来源 **默认 `enabled: false`**，因为它们的定价页含短/长上下文分档、多种缓存写入档或需要 JS，通用解析器还不能唯一取价，启用前需要补专用适配器。新增厂商：在 `sources.json` 加一条（`official_hosts`、`pricing_urls`、`adapter`），复杂页面写一个 `pricing/adapters/vendor_*.py`，不需要改账本核心。

### 数据文件

都在插件自己的数据目录（`<AstrBot 数据目录>/plugin_data/astrbot_plugin_ctx_view/`），**不修改 AstrBot 的数据库**：

```text
price_catalog.json      当前有效目录（没有同步过时等于内置快照）
versions/<版本>.json    每次发布的完整快照（保留最近 N 个，用于回滚）
price_candidates.json   待确认的新模型 / 调价
price_history.jsonl     追加式操作记录
manual_prices.json      手工价与锁定
sync_status.json        各官方来源的最近同步状态
pending_models.json     补价队列
price_cache/            官方页面抓取缓存（哈希/ETag/Last-Modified）
cn_holidays/<年>.json   同步下来的国务院放假安排（覆盖内置快照）
cn_holidays/status.json 节假日表最近同步状态
```

价格记录格式（一条目录记录）：

```json
{
  "provider": "deepseek",
  "channel": "official",
  "model": "deepseek-flash",
  "aliases": ["deepseek-v4-flash"],
  "currency": "USD",
  "unit_tokens": 1000000,
  "prices": {
    "input_miss": {"peak": 0.30, "offpeak": 0.15},
    "input_hit": {"peak": 0.006, "offpeak": 0.003},
    "output": {"peak": 1.20, "offpeak": 0.60}
  },
  "peak_rule": {"timezone": "UTC", "windows": [["01:00","04:00"],["06:00","10:00"]], "weekdays": [1,2,3,4,5], "exclude_cn_public_holidays": true},
  "source_url": "https://api-docs.deepseek.com/quick_start/pricing",
  "source_type": "official_web",
  "fetched_at": "2026-12-27T01:00:00+08:00",
  "parser_version": "deepseek-v1",
  "status": "active",
  "locked": false
}
```

- `prices` 的计费项：`input_miss`、`input_hit`、`output` 参与计费；`cache_write_5m`、`cache_write_1h`、`reasoning_output`、`request` 只进目录（AstrBot 请求表没有对应用量字段，不计入费用，面板会显示但不参与计算）。
- `next_prices` + `effective_at`：官方页里的「X 起涨价」，到时间自动切换，不需要重新同步。
- 峰谷规则支持时区、峰时窗口、适用星期、`holidays` / `workdays`（全部手写进规则）以及 `exclude_cn_public_holidays`（用自动节假日表 + 手工 `peak_holidays` 排除中国法定节假日）。模型账本按官方规则判断，通用的 `peak_workdays`（调休上班日）只影响旧的全局峰谷规则：DeepSeek 等官方口径按周一至周五，周末补班也按谷时。
- 官方站点写非洲时区的以原页为准；日期按 UTC 零点解析，属于近似。

### 价格优先级

```text
价格中心 / 配置里的手工价（锁定或非锁定）
  > 用户导入的价格快照
  > 官方目录（同步确认 / 内置快照）
  > 显式开启的默认价
  > 待计价
```

手工价存在独立文件里，同步只写官方目录，因此 **不会被任何后台任务覆盖**。

### 命令

| 命令 | 作用 |
| --- | --- |
| `/模型账本` | 今日汇总：已计价费用（分币种）、请求数、模型数、Top 模型、待计价数、目录版本 |
| `/模型账本 今日` / `昨日` / `本周` / `近7天` / `近30天` / `本月` / `累计` | 指定时间范围 |
| `/模型账本 <模型名>` | 单模型明细（支持名称片段；没有调用记录但目录里有也会列出来） |
| `/模型价格` | 价格目录版本、待确认数、待补价数、各来源最近同步状态 |
| `/模型价格 同步` | 异步触发一次官方价格检查与节假日表同步（不阻塞消息） |
| `/模型价格 待确认` | 列出待确认的调价/新模型 |
| `/模型价格 节假日` | 中国法定节假日表：各年放假/调休天数、内置或已同步、最近同步状态 |
| `/模型价格 节假日 同步` | 只同步节假日表（当年与次年） |
| `/模型未计价` | 列出还没计价的模型、请求量与原因 |
| `/模型识别` | 各渠道主机是否为官方、模型匹配/计价状态、识别覆盖率与自动计价覆盖率 |

### 网页 API

所有接口仍注册在 `/astrbot_plugin_ctx_view/...` 下，前端用 `bridge.apiGet/apiPost`：

```text
GET  models/overview  models/compare  models/trend  models/detail
GET  models/registry  models/export（kind=compare|detail，CSV）
GET  prices/catalog   prices/candidates  prices/sources  prices/export
POST prices/sync      prices/apply      prices/ignore
POST prices/lock      prices/import     prices/rollback
```

写操作只改插件自己的价格目录与手工价，不碰 AstrBot 的请求数据库。

---

## 聊天命令

| 命令 | 别名 | 作用 |
| --- | --- | --- |
| `/上下文` | `看上下文`、`ctx`、`上下文长度` | 当前会话上下文明细 + 今日/本周/本月/累计汇总 |
| `/上下文今日` | `ctx今日` | 今天一共花了多少、发了几个请求 |
| `/上下文统计` | `上下文花费`、`ctxstats` | 最近 `stats_days` 天（默认 14）的汇总、模型分布与延迟 |
| `/上下文全部` | `全部上下文`、`所有上下文`、`ctxall` | 列出所有会话（按最近活动排序） |
| `/上下文帮助` | `ctxhelp` | 查看命令用法说明 |
| `/模型账本` | `model_ledger`、`ledger` | 按模型独立计价的多模型账本（见上） |
| `/模型价格` | `model_price`、`modelprice` | 官方价格目录状态；`同步` / `待确认` / `节假日` 子命令 |
| `/模型未计价` | `model_unpriced` | 还没计价的模型与原因 |
| `/模型识别` | `model_registry` | 渠道识别与官方价匹配情况 |

输出示例（`/模型账本 今日`）：

```text
【模型账本 · 今日】
已计价 ¥3.26 / $0.42 · 42 次请求 · 3 个模型

deepseek-flash         24 次      $0.84  命中 91.2%  官方价
glm-5.3-flash          11 次      ¥1.15  命中 63.4%  官方价
kimi-k3                 7 次      ¥1.27  命中 72.8%  官方价

另有 2 次请求未计价，未计入上面的费用。
补价队列 1 个模型，待确认调价 0 条。
价格目录：2026.12.27.2 · 同步于 2026-12-27T04:00:00+08:00
```

---

## 统计口径与峰谷计价

- **上下文 token**：取该会话最新一条请求记录的 `token_input_other + token_input_cached`（AstrBot 4.30.2 起优先读 `chat_request_stats`，兼容历史 `provider_stats`），反映模型最近一次实际看到的上下文大小。
- **消息条数**：取最近一次 `context.rebased` 快照长度加上后续 `message.appended` 事件数；无请求记录的旧会话按 payload 字符数估算（`字符数 // 2`，界面标注 `≈`）。
- **单次花费（旧口径 / 大肥鱼账本页、/上下文* 命令）**：`(未命中 × price_miss + 命中 × price_hit + 输出 × price_out) × 峰谷系数`。
- **缓存省下**：把命中的 token 按未命中单价重算后的差额，仅用于展示节省效果。
- **统计窗口与时区**：库内 UTC 时间按本机时区换算后分桶；**本周**按自然周（周一 00:00 至今），**本月**按自然月（1 日 00:00 至今）。
- **官方峰谷 vs 原价上限**（旧口径）：
  - 默认走 **官方 API 口径**（`billing_mode = official`）：东八区周一至周五（不含法定节假日）`09:00–12:00`、`14:00–18:00` 为峰时（原价），其余时段（午休、夜间、周末及法定节假日全天）乘 `offpeak_discount`（默认 `0.5`，即五折）。
  - 顶栏可随时切到 **「原价上限」**（`list`）不套折扣估算上限，两个口径的差额即谷时折扣节省金额。
- **模型账本口径**：每条请求按 (模型, 渠道) 解析价格后现算；有官方分时规则（如 DeepSeek）就用目录里的规则（UTC 窗口、星期、节假日），没有规则的模型按 `standard` 价；手工价 / 默认价没有分时规则时仍套用旧的全局峰谷规则；`list` 口径一律用峰价 / 标准价不打折。汇率只在 `usd_cny_rate > 0` 时用于总览折算，否则分币种汇总。DeepSeek 的官方规则按 UTC 周一至周五（不含中国法定节假日），**周末（包括调休补班日）一律谷时**；`peak_workdays` 只用于旧的全局峰谷规则。
- 费用均为按 token 单价估算，不含平台赠送、余额抵扣或特殊计费，实际扣费请以服务商账单为准。

### 中国法定节假日表（v1.5.3）

- 数据源是 [holiday-cn](https://github.com/NateScarlet/holiday-cn)：它每天抓取国务院办公厅的放假通知，按年提供 JSON（`days[].isOffDay` 为 `true` 是放假，`false` 是调休上班），并带公告链接。GitHub 镜像不可达时回退到 [timor.tech](https://timor.tech/api/holiday) 的免费节假日 API（同口径，2027 年数据已与 holiday-cn 核对一致）。
- 插件内置 2024–2027 年的快照（`pricing/cn_holidays.json`）；后台每天同步当年与次年，写入插件数据目录的 `cn_holidays/<年>.json`，同步文件优先于内置快照。国务院尚未发布次年安排时记为「未发布」，不会清掉已有数据；网络失败时继续用上一版。
- 自动表只提供日期清单：旧峰谷规则用「法定节假日 + 调休上班日」，DeepSeek 等带 `exclude_cn_public_holidays` 的官方规则只用法定节假日、仍按周一至周五判断——**周末即使是调休补班日，DeepSeek 也按谷时**。
- `peak_holidays` / `peak_workdays` 是手工叠加项：填了就会叠加在自动表上（临时调整用）。自动表可在配置里用 `cn_holidays_enabled` 关闭，用 `cn_holidays_url_template` 换成自己的镜像。
- 查看与手动同步：`/模型价格 节假日`、`/模型价格 节假日 同步`；`/模型价格 同步` 也会顺带同步节假日表。

---

## 安装

### 方式一：上传 `.zip` 安装包（推荐）

在 AstrBot 面板进入 **「插件 → 安装插件 → 上传文件」**，选择打包好的 `astrbot_plugin_ctx_view-v1.5.3.zip` 上传即可；面板会自动识别顶层目录并加载。

### 方式二：Git 克隆 / 手动拷贝

```bash
git clone https://github.com/kkbeee/astrbot_plugin_ctx_view.git
```

将 `astrbot_plugin_ctx_view` 完整目录放到 AstrBot 的插件目录下：

```text
<AstrBot 数据目录>/plugins/astrbot_plugin_ctx_view
```

然后到面板重载插件或重启 AstrBot（AstrBot 4.30 默认未开启文件热重载，修改插件文件后需手动重载一次）。

---

## 配置项

在 AstrBot 面板 **「插件 → 大肥鱼账本 → 配置」** 中可调整全部 32 项配置（对应 `_conf_schema.json`）：

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `db_path` | 空 | `data_v4.db` 路径，留空自动探测 AstrBot 数据目录与 launcher 实例目录 |
| `max_context_tokens` | `1000000` | 模型上下文上限（仅用于计算百分比，填 `0` 不显示） |
| `price_miss` | `2.0` | 未命中输入单价（元 / 百万 token） |
| `price_hit` | `0.04` | 命中输入单价（元 / 百万 token） |
| `price_out` | `8.0` | 输出单价（元 / 百万 token） |
| `model_prices` | 空 | 按模型覆盖单价的 JSON，如 `{"deepseek-reasoner": {"miss": 4, "hit": 0.04, "out": 16}}`；模型账本里按手工价生效，优先于官方目录 |
| `allow_default_price_for_unknown` | `false` | 未匹配到价格的模型是否按默认单价估算（默认关：显示待计价、不计入费用） |
| `official_price_sync_enabled` | `true` | 启用官方价格每日同步 |
| `official_price_sync_interval_hours` | `24` | 检查间隔（小时，最小 1） |
| `official_price_sync_on_startup` | `true` | 启动后异步检查一次（启动 20 秒后执行） |
| `official_price_sync_timeout_seconds` | `15` | 单个官方页面抓取超时（秒，最小 3） |
| `official_price_auto_fill_new_models` | `true` | 新模型自动填充官方价 |
| `official_price_auto_apply_updates` | `false` | 已有模型调价自动生效（超过阈值的仍需确认） |
| `official_price_change_review_threshold` | `0.1` | 价格变化提醒阈值（10%），超过则必须确认 |
| `official_price_allow_unverified_channel` | `false` | 渠道无法确认时也按同名官方价估算 |
| `price_sync_retries` | `2` | 抓取失败重试次数 |
| `catalog_history_keep` | `10` | 保留的历史版本数 |
| `display_currency` | `CNY` | 总览折算的展示币种 |
| `usd_cny_rate` | `0.0` | USD → CNY 汇率；填 0 不换算（总览按币种分别汇总） |
| `daily_budget` | `0.0` | 日预算（元，填 `0` 不启用） |
| `monthly_budget` | `0.0` | 月预算（元，填 `0` 不启用） |
| `billing_mode` | `official` | 默认计费口径：`official`（官方峰谷价）或 `list`（原价上限） |
| `offpeak_enabled` | `true` | 是否套用旧的全局峰谷折扣 |
| `peak_windows` | `[["09:00","12:00"],["14:00","18:00"]]` | 峰时窗口（东八区，支持 JSON 二维数组或 `09:00-12:00,14:00-18:00`） |
| `peak_weekdays` | `1-5` | 按工作日计价的星期（`1`=周一 … `7`=周日） |
| `peak_holidays` | 空 | 手工补充的法定节假日（全天谷时），逗号分隔 `YYYY-MM-DD`；自动节假日表已覆盖 2024 年起的放假安排，这里填的日期会叠加（临时调整用）；DeepSeek 的官方峰谷规则也会排除这些日期 |
| `peak_workdays` | 空 | 手工补充的调休上班日（按工作日计价），逗号分隔 `YYYY-MM-DD`；只影响旧的全局峰谷规则，DeepSeek 官方规则周末一律谷时 |
| `cn_holidays_enabled` | `true` | 自动使用中国法定节假日表（内置快照 + 每日同步） |
| `cn_holidays_sync_enabled` | `true` | 每天从 holiday-cn 同步当年与次年的放假安排 |
| `cn_holidays_url_template` | 空 | 自定义按年 JSON 地址模板（`{year}` 占位）；留空用 holiday-cn 两个镜像 + timor.tech 兜底 |
| `offpeak_discount` | `0.5` | 谷时折扣系数（`0.5` 即五折） |
| `stats_days` | `14` | 统计页、模型账本默认天数与 `/上下文统计` 默认展示天数（1–90） |
| `recent_count` | `3` | 聊天命令里显示最近几次请求 |
| `all_limit` | `15` | `/上下文全部` 最多列出的会话数 |
| `show_model` | `false` | 聊天输出最近请求列表里是否附带模型名 |

---

## 项目结构

```text
astrbot_plugin_ctx_view/
├── .gitignore             # Git 忽略规则（缓存、日志、IDE 配置）
├── LICENSE                # MIT 开源许可证
├── README.md              # 项目说明文档
├── logo.png               # 插件图标（512×512 PNG）
├── metadata.yaml          # 插件元信息与 views 页面声明
├── _conf_schema.json      # 面板配置项 Schema
├── main.py                # 插件入口：聊天命令、配置读取与 Web API 注册
├── ctx_core.py            # 单会话上下文明细收集（纯标准库）
├── ctx_stats.py           # 全局费用聚合与趋势统计（旧口径，纯标准库）
├── model_registry.py      # 渠道识别：provider_id → provider source → 主机 → 官方厂商
├── price_book.py          # 分模型计价：手工价 / 官方目录 / 默认价 / 待计价 + 峰谷 + 下次调价
├── model_stats.py         # 模型对比、趋势、下钻、总览、覆盖率、CSV
├── pricing/
│   ├── schema.py          # 价格 Schema 与校验
│   ├── matcher.py         # 模型名匹配（精确 / 别名 / 去前缀 / 歧义）
│   ├── catalog.py         # 目录存取、版本、候选、回滚、手工价、补价队列
│   ├── sync.py            # 抓取 → 解析 → 校验 → 比对 → 候选/发布
│   ├── sources.json       # 官方来源注册表（4 个启用 + 7 个待适配）
│   ├── builtin_catalog.json  # 内置价格快照（2026-12-27，4 厂商 16 模型）
│   ├── cn_holidays.py     # 中国法定节假日表：解析 / 存储 / 同步 holiday-cn
│   ├── cn_holidays.json   # 内置放假安排快照（2024–2027）
│   └── adapters/
│       ├── base.py            # 适配器基类与 ParsedPrice / build_entry
│       ├── html_tables.py     # 标准库 HTML 表格 / 可见文本提取
│       ├── vendor_deepseek.py # DeepSeek「Models & Pricing」页（峰谷 + 别名）
│       ├── vendor_kimi.py     # Kimi 定价页（JSX 表格 + 缓存写入档）
│       ├── vendor_google.py   # Google Gemini 定价页（分节 + 促销价生效时间）
│       ├── generic_document.py# Markdown 表格（智谱 .md 文档）
│       ├── generic_table.py   # 通用 HTML 表格（待启用来源）
│       └── structured_json.py # 官方 JSON（带字段映射）
├── tests/
│   ├── test_model_ledger.py   # 50 个离线测试（unittest / pytest 均可跑）
│   └── fixtures/              # 2026-12-27 抓取的官方页面样本（DeepSeek/Kimi/智谱/Google）
└── views/
    └── context/             # 大肥鱼账本页面（含页内模型账本选项卡）
        ├── index.html       # 主页面 + <template> 模型账本标记
        ├── style.css
        ├── app.js
        ├── model_ledger.css # Shadow DOM 内样式（:host）
        └── model_ledger.js  # 挂载 Shadow DOM 并加载模型账本数据
```

### 独立脚本调用示例

```python
import ctx_core, ctx_stats

prices = ctx_core.Prices(2.0, 0.04, 8.0)
data = ctx_core.collect(ctx_core.find_db(), prices=prices)
print(data["selected"]["label"], data["selected"]["ctx"])

summary = ctx_stats.compute(ctx_core.find_db(), days=14, prices=prices)
print(summary["today"]["cost"], summary["by_model"])
```

模型账本侧不依赖 AstrBot，可以这样离线用：

```python
from pricing.catalog import CatalogStore, load_sources
from model_registry import ChannelResolver
from price_book import PriceBook
from model_stats import Ledger

store = CatalogStore("path/to/plugin_data/astrbot_plugin_ctx_view")
resolver = ChannelResolver("path/to/AstrBot/data/cmd_config.json", load_sources())
book = PriceBook(store.entries(), manual_items=store.manual_items(), resolver=resolver)
ledger = Ledger("path/to/AstrBot/data/data_v4.db", book, basis="official")
print(ledger.compare()["rows"][:1])
```

### Web 视图开发接口

前端通过 AstrBot 官方视图桥 `window.AstrBotPluginView` 调后端接口：

```js
const bridge = window.AstrBotPluginView;
await bridge.ready();
const overview = await bridge.apiGet("models/overview", { start, end });
const rows = await bridge.apiGet("models/compare", { start, end });
await bridge.apiPost("prices/sync", {});
```

模型账本标记现在内联在 `views/context/index.html` 的 `<template id="model-ledger-template">` 中，由 `model_ledger.js` 挂载到 `#model-ledger-root` 的 Shadow DOM，样式与 ID 不污染大肥鱼账本；它直接使用同一页面的 `window.AstrBotPluginView`。AstrBot 仪表盘会用不带 `allow-same-origin` 的 sandbox iframe 加载插件页面，嵌套 iframe 无法访问父页桥接，所以这里没有使用 iframe。另注意：AstrBot 的插件页面服务只会在 HTML 完全不含 `/api/plugin/page/bridge-sdk.js` 时把 SDK 追加到 `</body>` 前（晚于前面的脚本）；页面若直接调用 `window.AstrBotPluginView`，必须像 `views/context/index.html` 一样把 bridge SDK 放在自己的脚本之前。

后端注册路径（`main.py`）：

```python
context.register_web_api("/astrbot_plugin_ctx_view/models/overview", self.api_models_overview, ["GET"], "...")
context.register_web_api("/astrbot_plugin_ctx_view/prices/sync", self.api_prices_sync, ["POST"], "...")
# …
```

---

## 测试

```bash
python -m pytest tests          # 或 python -m unittest discover -s tests
```

离线测试使用 `tests/fixtures/` 里 2026-12-27 抓取的官方定价页（DeepSeek / Kimi / 智谱 / Google）和一个按 `chat_request_stats` 结构造的小数据库，不联网、不需要 API Key，覆盖：

- 价格 Schema 校验与单位归一；内置目录全部条目通过校验；
- 4 个适配器的解析结果（峰谷、缓存写入、别名、DeepSeek 模型版本派生别名、Google 促销价生效时间、智谱 Markdown 表格）；
- 同步：首次发布、内容不变不发布、调价进候选、自动填充开关、阈值、来源失败回退、抓取卡住时的硬超时、模型下线标记、手工价不被覆盖、版本回滚；
- 计价：官方精确/别名匹配、峰谷与原价口径、节假日、第三方参考价、未知渠道待确认、默认价显式开关、下次调价生效、空模型名；
- 节假日表：内置快照与 2027 年国务院公告一致、放假/调休拆分（`isOffDay`）、同步文件覆盖内置、镜像回退与次年未发布、旧峰谷规则用调休上班日、DeepSeek 元旦谷时且周末补班仍谷时；
- 聚合：模型+渠道分组、未计价不计入总费用、覆盖率、趋势、明细分页、补价队列、CSV。

---

## 已知限制

- 仅读取 AstrBot 4.30+ 的 `data_v4.db`（依赖 `conversations_v3`、`conversation_events`、`provider_stats` / `chat_request_stats`），不支持 4.30 之前的旧数据库结构。
- 只统计写入了请求表的记录；未写入 token 的异常中断请求仅计入失败次数。
- 统计页与命令行均以只读模式访问 SQLite，不修改或写入 AstrBot 数据库。
- 官方价格同步只覆盖 `sources.json` 中启用的 4 个来源；其余厂商待补专用适配器后启用。新模型如果不在内置快照里，要等到下一次同步或手工填价后才有价格。
- 峰谷规则以官方页面为准；中国法定节假日表自动维护（自动表尚未发布的年份退回内置快照，仍缺的日期按星期判断，要精确可手工往 `peak_holidays` 里补）。带「X 起生效」的促销价按 UTC 零点切换，官方若按当地时间零点切换会有小时级误差。
- 内置快照是 2026-12-27 的抓取结果，价格会变；请保持 `official_price_sync_enabled=true`，并在面板「价格中心」确认调价。
- 部分网络环境无法直连 `ai.google.dev` 时，Google 价格来源会连续超时并在 3 次失败后暂停自动同步，Gemini 行显示「可能过期」；内置迁移别名仍会叠加在有效目录上（如 `gemini-4-argon` → `gemini-4-carbon`），恢复网络后在价格中心点「立即同步」即可刷新价格。
- AstrBot 请求表没有缓存写入、推理输出、按次计费等字段，这些计费项只进价格目录、不计入第一版费用；面板会显示但不参与计算。
- 汇率不自动同步，需手动配置 `usd_cny_rate`；面板明确标注「按请求发生时的价格估算」。
- 官方 API 之外的渠道（第三方中转、自建反代、本地模型）默认不会自动套官方价；若在配置里开启 `official_price_allow_unverified_channel=true`，会按同名官方价估算并在识别里注明渠道不是官方 API。同名模型的第三方价格也可以手工填价，或点「按官方参考价估算」生成手工价。
- 旧的 `/上下文*` 命令与「大肥鱼账本」页面仍是全局默认价口径，与模型账本口径不同；模型账本是唯一按模型独立计价的入口。
- 第一版没有 `on_llm_response` 主动补录：如果请求表缺模型名/Token，只会显示「未识别」，不会另建账本。

---

## 更新日志

- **v1.5.3**
  - 峰谷计价自动维护中国法定节假日表：内置 2024–2027 年国务院放假安排快照（`pricing/cn_holidays.json`），后台每天从 holiday-cn 同步当年与次年（GitHub 镜像不可达时回退 timor.tech；失败继续用内置快照，次年未发布时记为未发布）。
  - DeepSeek 等官方峰谷规则自动排除法定节假日；周末（包括调休补班日）一律谷时，不再受 `peak_workdays` 影响（`peak_workdays` 只用于旧的全局峰谷规则）。
  - 新增 `/模型价格 节假日`、`/模型价格 节假日 同步`，`/模型价格 同步` 会顺带同步节假日表；新增配置 `cn_holidays_enabled`、`cn_holidays_sync_enabled`、`cn_holidays_url_template`。
  - 离线测试 50 个（新增节假日表解析、timor 回退格式、同步回退、内置快照与 DeepSeek 峰谷回归测试）。
- **v1.5.2**
  - 修复聚合渠道模型名未计价：DeepSeek 适配器从官方页 `MODEL VERSION` 行派生 `deepseek-v4.1-flash` 别名（映射到 `deepseek-flash`），内置目录也补入该别名；`gemini-4-argon` 作为 `gemini-4-carbon` 的弃用迁移别名加入内置目录。
  - 有效目录会叠加内置目录已有的别名，本地目录尚未同步到新模型或解析器未输出的别名也能匹配；补充对应的 Schema、适配器与计价回归测试，离线测试 42 个。
  - 补充第三方渠道 `official_price_allow_unverified_channel` 的实际行为说明与 Google 价格来源超时暂停说明。
- **v1.5.1**
  - 修复「模型账本」独立页桥接未加载（bridge SDK 被注入在 `app.js` 之后）的问题；将模型账本并入「大肥鱼账本」页面作为页内「模型账本」选项卡，移除侧栏独立入口；使用 Shadow DOM 隔离样式与 ID，避免 AstrBot 仪表盘 sandbox iframe 下嵌套 iframe 无法访问桥接的问题。
  - 新增 Web 视图嵌入回归测试；离线测试 40 个。
- **v1.5.0**
  - 新增 **模型账本**（`模型 + 渠道` 独立计价）：未匹配到价格的模型显示「待计价」，不再套全局默认价；新增 `/模型账本`、`/模型价格`、`/模型未计价`、`/模型识别` 命令与「模型账本」面板（模型对比、费用趋势、单模型下钻、价格中心、来源与识别）。
  - 新增渠道识别：读取 AstrBot 的 provider source `api_base`，只有官方主机才自动套官方价；第三方中转只给参考价，可一键按官方参考价估算。
  - 新增内置官方价格目录（DeepSeek / Kimi / 智谱 / Google，2026-12-27 快照，16 个模型）与每日同步管线（4 个启用来源、4 个专用/通用适配器、来源注册表、Schema 校验、失败回退、版本与回滚）。
  - 新增待确认调价、手工价锁定、价格快照导入导出、来源状态、补价队列。
  - 新增 39 个离线测试与官方页面夹具。
  - 旧命令与「大肥鱼账本」页面保持原口径不变，用于对照。
- **v1.4.0**
  - 插件与面板更名为 **「大肥鱼账本」**，更换全新 `512×512` `logo.png` 图标。
  - 修复「本周花费」统计口径，改为按自然周（周一 00:00 至今）精确累计；同步修复自然月口径与时区换算。
  - 统计页费用趋势默认展示 **今天（24 小时）**，新增 **今天 / 昨天 / 近 7 天 / 近 14 天 / 近 30 天** 一键切换与 **日历自定义起止日期** 查询，支持多日柱状图点击下钻。
  - 顶栏新增独立常驻峰谷状态胶囊与切换倒计时，支持全局「官方峰谷 / 原价上限」口径切换。
  - 修复 `/上下文` 等聊天命令在 `yield` 后未调用 `event.stop_event()` 导致偶发穿透触发模型/语音回复的问题。
  - 重写并脱敏新版 `README.md`。

---

## 许可

本项目基于 **MIT License** 开源，详见 [LICENSE](./LICENSE)。
