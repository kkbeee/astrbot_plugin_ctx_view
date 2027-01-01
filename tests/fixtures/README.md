# 官方定价页样本

这些是 2026-12-27 抓取的公开定价页，仅用于离线解析测试（`tests/test_model_ledger.py`），
不联网、不需要 API Key。价格会变化，测试断言只针对抓取当天页面上的数值。

| 文件 | 来源 | 说明 |
| --- | --- | --- |
| `deepseek_pricing.html` | https://api-docs.deepseek.com/quick_start/pricing | 模型表（峰谷两档价）、别名脚注、峰时窗口脚注 |
| `kimi_pricing.html` | https://platform.kimi.com/docs/pricing/chat | Mintlify 页面，表格是内嵌 JSX；含缓存写入 5min / 1h |
| `gemini_pricing.html` | https://ai.google.dev/gemini-api/docs/pricing | 按模型分节的定价页，表格被实体转义过；含 2027-01-01 生效的促销价 |
| `gemini_pricing_raw_tables.html` | 同上（另一次抓取） | 同一页面把表格作为真正的 HTML 元素返回的变体，验证两种形态都能解析 |
| `zhipu_pricing.md` | https://docs.bigmodel.cn/cn/guide/start/pricing.md | 官方 Markdown 文档，含多张价格表与分档价 |

如果更新了这些样本，请同步检查 `pricing/adapters/*` 的解析结果与 `tests/test_model_ledger.py` 的断言。
