# 正式市场证据

## 配置

本机 `.env` 使用以下名称，值不得写入命令、plist、日志、截图或 Git：

- `ALPACA_API_KEY`
- `ALPACA_SECRET_KEY`
- `MASSIVE_API_KEY`
- `SEC_USER_AGENT`

`SEC_USER_AGENT` 必须是可联系的“应用名 邮箱”。API key 只说明已配置，不说明套餐、许可或数据权限可用。

## 证据职责

- Alpaca SIP：对同一股票、日期和 `feed=sip`、`timeframe=1Day` 请求分别保存 `adjustment=raw` 与 `adjustment=all` 两份不可变收据。raw 提供原始 OHLCV、trade count 和 provider VWAP，并与 Massive 核验；all 的官方复权 OHLC 用于收益与回测。日期/股票网格及 OHLC 调整比例必须自洽。
- Massive：只核验当前决策股票池加 SPY/QQQ 最近 729 个自然日的未复权 OHLCV；按免费层 5 次请求/分钟串行抓取。十年回测主面板仍来自 Alpaca SIP，验收器会拒绝把 Massive 的两年范围包装为十年覆盖。
- Alpaca 与 Massive 公司行动：两边原始响应和标准化事件都进入正式 manifest，用于拆股、分红归因和独立核验；可选 Twelve Data 只追加 raw/splits 候选检查。来源整体缺失会阻止发布；事件元数据不能精确互认时留下逐事件警告，不用猜测值重建复权价，也不再删除整只股票。只有 Alpaca 官方 all 视图缺行或与 raw OHLC 的调整比例冲突时才隔离相应股票。
- SEC EDGAR：只使用带 `filed_at`、accession、period、unit 的点时事实；质量、资产负债表质量、盈利收益率、自由现金流收益率按固定公式生成候选。缺失保持 `null`，同一可得时间存在歧义则 fail closed。

手动小范围刷新只发送公开股票代码：

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime \
  operations evidence-refresh --symbols AAPL,SPY \
  --start 2026-08-17 --end 2026-08-21
```

安全错误含义：

| 代码 | 含义 | 处理 |
| --- | --- | --- |
| `evidence_rate_limited` | 供应商限流，或 Alpaca Basic 仍处于最新 SIP 的 15 分钟历史访问限制窗口 | 保留游标与旧证据，等待服务端窗口后按同一请求重试；不要误报为永久套餐缺失 |
| `evidence_entitlement_unavailable` | 凭据有效，但在不属于上述 15 分钟窗口的请求上仍缺少 SIP/产品权限 | 核对 Alpaca Market Data 套餐；不能退回 IEX 或合成 VWAP |
| `evidence_provider_unavailable` | 网络或上游暂时不可用 | 不推进正式证据；保留上一份完整产品 |
| `evidence_invalid_response` | 来源结构、边界或数值不符合固定契约 | 停止使用该响应并检查供应商变更 |
| `evidence_conflict` | 行情核验或公司行动经济事实不一致 | 人工核对官方公告和原始收据，不允许覆盖门槛 |

正式回测只接受数据库绑定、内容寻址、逐行可得时间和来源 receipt 均能重验的证据。没有正式公司行动或 provider VWAP 时返回结构化 unavailable；不会把 close 冒充 VWAP，也不会用当前 SEC 页面值回填历史。

Massive 正式行情核验使用 `/v2/aggs/ticker/{ticker}/range/1/day/{from}/{to}`，公司行动使用 `/stocks/v1/splits` 与 `/stocks/v1/dividends`；两类数据均保留每页原始响应、请求范围和校验值。免费计划的历史深度或限额若变化，系统按真实响应结构化失败，不会扩大日期、轮询加速或切换 Demo。Massive 公司行动现在是正式八源 manifest 的独立核验角色；当前 split 合同缺少完整生命周期日期时只保留原始页，不能补造字段或冒充可晋级事件。

状态页的 “SIP 健康” 不是“曾经成功抓过一只股票”。最新 receipt 必须覆盖当前 LIVE 股票池、实际持仓、SPY、QQQ 和当前交易日，并且逐股票持久化行与 artifact 都可复验；范围不全或时效落后显示“正式 VWAP 覆盖待更新”。
