# 正式市场证据

## 配置

本机 `.env` 使用以下名称，值不得写入命令、plist、日志、截图或 Git：

- `ALPACA_API_KEY`
- `ALPACA_SECRET_KEY`
- `MASSIVE_API_KEY`
- `SEC_USER_AGENT`

`SEC_USER_AGENT` 必须是可联系的“应用名 邮箱”。API key 只说明已配置，不说明套餐、许可或数据权限可用。

## 证据职责

- Alpaca SIP：`feed=sip`、`timeframe=1Day`、`adjustment=raw` 的逐股票/交易日 OHLCV、trade count 和 provider VWAP；保存原始响应页、请求身份、可得时间和 SHA-256。
- Alpaca + Massive：拆股和分红独立抓取，只有两源在类型、代码、日期和数值上精确一致才是 `confirmed`。单源、冲突、歧义、迟到和字段不全都不能进入正式回测。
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
| `evidence_entitlement_unavailable` | 凭据有效但 SIP/产品权限不足 | 核对 Alpaca Market Data 套餐；不能退回 IEX 或合成 VWAP |
| `evidence_rate_limited` | 供应商限流 | 保留游标与旧证据，等待后按同一请求重试 |
| `evidence_provider_unavailable` | 网络或上游暂时不可用 | 不推进正式证据；保留上一份完整产品 |
| `evidence_invalid_response` | 来源结构、边界或数值不符合固定契约 | 停止使用该响应并检查供应商变更 |
| `evidence_conflict` | 公司行动两源不一致 | 人工核对官方公告，不允许覆盖门槛 |

正式回测只接受数据库绑定、内容寻址、逐行可得时间和来源 receipt 均能重验的证据。没有正式公司行动或 provider VWAP 时返回结构化 unavailable；不会把 close 冒充 VWAP，也不会用当前 SEC 页面值回填历史。

Massive 使用当前 `/stocks/v1/splits` 与 `/stocks/v1/dividends` 合同，不再调用已弃用的 `/v3/reference/*`。当前 split 响应没有 declaration、record、payable 等完整生命周期日期时，Northstar 会保留原始 receipt 但判定为字段不全；不会根据 execution date 猜测其他日期。dividend 同样只接受供应商明确返回且通过严格类型/日期校验的字段。

状态页的 “SIP 健康” 不是“曾经成功抓过一只股票”。最新 receipt 必须覆盖当前 LIVE 股票池、实际持仓、SPY、QQQ 和当前交易日，并且逐股票持久化行与 artifact 都可复验；范围不全或时效落后显示“正式 VWAP 覆盖待更新”。
