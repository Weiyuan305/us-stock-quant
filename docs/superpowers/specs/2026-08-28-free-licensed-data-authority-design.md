# Northstar 免费授权数据权威与正式证据设计

- 日期：2026-08-28
- 状态：方案 A 已口头确认，等待书面规格复核
- 适用项目：`us-stock-quant`
- 产品模式：真实数据、人工执行、禁止自动下单

## 1. 结论

Northstar 不再把“API 已配置”视为数据可以用于正式决策的充分条件。正式决策必须同时满足：来源条款允许当前用途、用户完成授权确认、Point-in-Time 语义成立、原始证据和派生结果可追溯、双源差异处于明确容差内。

本设计采用以下免费或免费额度内的数据链：

```text
Alpaca 已完成交易日 SIP 日线（行情主证据）
  + Twelve Data 日线（行情核验与拆股辅助）
  + Alpaca Corporate Actions / Nasdaq Events / SEC（公司行为证据）
  + SEC EDGAR（点时基本面）
  + 美国财政部 XML（无风险利率与期限结构）
  + Wikimedia 固定修订版（S&P 500 点时股票池）
  -> 不可变 Data Manifest
  -> 正式因子、回测和今日决策
```

Massive、Cboe 和 FRED 从默认正式分析链移除。它们的适配器可以为了兼容旧工件或显式许可后的诊断而保留，但配置密钥本身不能自动授予 `live_decision`、`historical_backtest` 或存储权限。

本设计替代 `2026-08-27-manual-actionable-factor-product-design.md` 中“Alpaca SIP + Massive + Cboe VIX + FRED”的来源组合；其他因子治理、人工执行和禁止自动下单规则保持不变。

## 2. 问题与根因

当前系统会把来源健康、接口可访问、数据条款、历史资格和正式决策资格混为同一状态，因而出现两类错误：

1. 数据能够下载，却没有证据证明允许存储、派生、回测或用于投资策略；
2. 数据暂时限流或首次历史引导未完成，界面却显示成永久不可用、空态或 Demo。

正式产品需要把这两类问题分开：授权是权限状态，引导是数据进度状态，供应商故障是运行状态，三者不得相互覆盖。

## 3. 目标与非目标

### 3.1 目标

- 使用真实、可追溯且具有明确用途边界的数据生成因子、回测和人工交易建议；
- 在免费额度下完成 10 年历史引导，允许跨日、断点续传且不重复计费；
- 对行情、拆股、股票池、基本面和宏观输入建立 Point-in-Time 证据；
- 保存最后一个合格的正式快照，在新一轮引导或限流期间继续展示其来源和年龄；
- 将缺授权、限流、结构变化、双源冲突和点时不完整显示为不同原因码；
- 让用户能够逐项确认其账户条款与用途，系统不得代替用户作法律事实声明。

### 3.2 非目标

- 不连接券商，不自动提交、修改或取消订单；
- 不把免费来源包装成实时 Level 1/Level 2 行情；
- 不使用 Demo、虚构值、未来数据或静默回退填补正式证据；
- 不保证某个供应商永久免费、永久可用或条款永不变化；
- 不让新闻、Agent 报告或单一辅助来源覆盖确定性正式结论。

## 4. 官方来源与准入矩阵

以下是截至 2026-08-28 的工程用途解释，不构成法律意见。系统保存用户实际确认的条款版本、文档哈希和确认时间；条款发生变化时，相关授权进入重新确认状态。

| 来源 | 正式职责 | 默认准入 | 官方依据与边界 |
|---|---|---|---|
| Alpaca Market Data | 已完成交易日 SIP 日线主证据 | 用户确认后准入 | [Market Data FAQ](https://docs.alpaca.markets/us/docs/market-data-faq) 说明免费账户可请求结束时间至少早于当前 15 分钟的历史 SIP；本项目不依赖付费实时 SIP |
| Twelve Data Basic | 日线双源核验、拆股辅助、持仓池外补数 | 用户确认后准入 | [Pricing](https://twelvedata.com/pricing) 标明 Basic 的 internal non-display usage 与额度；[Terms](https://twelvedata.com/terms) 和用户套餐共同限定处理、保存与派生用途 |
| Alpaca Corporate Actions | 公司行为主证据 | 用户确认后准入 | 权限与市场数据协议随账户而定，必须单独确认用途，不能由行情权限推断 |
| Nasdaq Trader | 上市身份与事件支持证据 | 准入 | [Symbol Lookup](https://nasdaqtrader.com/Trader.aspx?id=symbollookup) 提供官方股票代码和事件数据；保存抓取时间、文件哈希与解析版本 |
| SEC EDGAR | 点时财报、申报与事实 | 准入 | [EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) 与 [Webmaster FAQ](https://www.sec.gov/about/webmaster-frequently-asked-questions)；遵守可识别 User-Agent 和访问频率要求 |
| U.S. Treasury | 3M、10Y 日度国债收益率 | 准入 | [Daily Interest Rate XML Feed](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed)；使用官方年度 XML，不经过 FRED |
| Wikimedia | S&P 500 当前成分和变更历史 | 署名与许可绑定后准入 | [Terms of Use](https://foundation.wikimedia.org/wiki/Policy%3ATerms_of_Use) 与 [MediaWiki Revisions API](https://www.mediawiki.org/wiki/API%3ARevisions)；固定 revision、署名和 CC BY-SA 信息 |
| Massive | 无默认正式职责 | 不准入 | [Market Data Terms](https://massive.com/legal/market-data-terms-of-service) 的个人用途与非展示/策略用途边界需要另行许可，不因 API Key 存在而准入 |
| Cboe VIX CSV | 无默认正式职责 | 不准入 | [Terms](https://www.cboe.com/terms) 和 [Use of Content](https://www.cboe.com/use-of-content) 对存储、派生和核验用途有限制；由自有行情计算 RV20 替代 |
| FRED CSV | 无默认正式职责 | 不准入 | [FRED Terms](https://fred.stlouisfed.org/legal/terms/) 对缓存、归档和自动化用途存在限制；由美国财政部原始 XML 替代 |

## 5. 权威来源合同

### 5.1 Alpaca 日线主证据

- 只请求已结束且距离当前至少 15 分钟的交易时段；默认正式刷新在美股收盘完成后运行；
- 保存 provider、feed、请求区间、接收时间、最后可用交易日、原始响应哈希和解析器版本；
- 日线价格必须明确调整语义，正式因子统一从未调整 OHLCV 与公司行为构造可复现的调整序列；
- 最新报价或付费实时 SIP 不属于正式日线决策的前置条件；
- Alpaca 暂时失败时不得用未知来源覆盖，使用最后合格快照并标明年龄。

### 5.2 Twelve Data 辅助证据

- 日线使用 `adjust=none` 与 Alpaca 比较 OHLC、收盘价和成交量；
- 仅对存在拆股候选或价格跳变的股票追加 `adjust=splits` 请求，用于推断和核对拆股比例；
- 实施持久化 API credits 预算：Basic 默认每分钟 8 credits、每日 800 credits；每个端点按实际 credit cost 扣减，并服从响应头和当前套餐，不能把一次请求固定等同于一个 credit；
- 请求按不可变 checksum 去重；成功、限流、失败和下次可重试时间均持久化；
- 当日额度耗尽返回 `rate_limited` 和预计重置日，不返回“不可用”或 Demo；
- 持仓新增且不在正式 60 股池内时，进入高优先级补数队列，并同步新闻、SEC 与今日决策分析。

### 5.3 公司行为

- Alpaca Corporate Actions 是拆股、分红、代码变更的主证据；
- Twelve Data 拆股调整差异、Nasdaq 事件和 SEC 文件是支持证据，不能无规则覆盖主证据；
- 拆股必须至少满足主证据与一个独立支持证据一致，或进入人工数据复核；
- 分红允许 Alpaca 主证据与 SEC 支持证据；如果无法证明精确除息日，不得猜测日期；
- 每个调整序列保存动作 ID、公告/生效/可用时间、旧新代码、比例、现金额、来源哈希和重算版本。

### 5.4 SEC Point-in-Time 基本面

- 事实只在 `accepted_at` 或能够证明的 `available_at` 之后进入因子；
- 同一事实的修订创建新版本，不覆盖旧版本；
- 因子查询必须按决策时点选择当时可见版本，禁止使用最新值回填历史；
- SEC 访问遵守可识别 User-Agent、节流和重试，拒绝响应不得转换为零值。

### 5.5 美国财政部收益率

- 从年度 XML 读取 3M 与 10Y Daily Treasury Par Yield Curve Rates；
- 保存年度 URL、公布日期、接收时间、原文哈希、字段映射和解析器版本；
- 缺少某期限时保留缺失，不用上一日值静默填充；需要前值的因子必须在 Factor Contract 中声明并标注数据年龄；
- FRED 不再参与正式利率输入或双源核验。

### 5.6 自有实现的市场波动状态

- 用 Alpaca SPY 已调整日收益计算 20 个交易日年化实现波动率：`std(log_return, ddof=1) * sqrt(252)`；
- 用过去 252 个可用交易日的 RV20 序列计算百分位，历史不足 252 个交易日时为 `point_in_time_incomplete`；
- 数据名、接口和界面统一为 `SPY RV20` / `20日实现波动率`，不得继续显示或存储为 VIX；
- 风险分数基于滚动百分位，不复用固定 VIX 数值阈值；
- Cboe 数据不再进入正式运行或验证链。

### 5.7 S&P 500 点时股票池

- 通过 MediaWiki API 获取页面固定 revision 的当前成分表与变更表；
- 从固定 revision 的当前成分集合，按变更事件倒序重建历史成员，并用目标日期之前最后可见的历史 revision 成分表作为定期锚点核验；
- 事件记录至少包含 effective_date、added、removed、source_revision、received_at 和 checksum；
- 每次股票池快照绑定 revision ID、revision timestamp、页面标题、署名、CC BY-SA 许可链接和解析器版本；
- 原始页面内容只存储在本机 runtime 证据目录，不复制进 Git 仓库；
- 变更表、历史 revision 锚点和重建集合无法连续对齐的日期为 `point_in_time_incomplete`，不能退回今天的成分股，也不能假设“Selected changes”表天然完整。

### 5.8 持仓池外股票

- “前 60”筛选逻辑保持不变；用户持仓自动并入正式数据队列和今日决策范围；
- 持仓价格主证据仍是 Alpaca，Twelve Data 作为辅助，Yahoo 和 Massive 不得成为正式权威来源；
- 若持仓新加入且历史尚未补齐，产品显示最后合格价格或精确引导进度；没有合格快照时显示 `bootstrap_in_progress`，不得给出虚构股数、金额或收益；
- 新闻和 AI 报告可以先完成，但不能覆盖行情和基本面缺口生成正式动作。

## 6. Data Authority Manifest

每次刷新生成不可变 manifest，并由今日决策、公司详情、因子研究和回测共同引用。核心字段如下：

```text
authority_manifest
  id, created_at, decision_as_of, status, parent_manifest_id
  provider_grants[]
    provider, dataset, scopes[], terms_url, terms_version
    terms_sha256, attested_by, attested_at, expires_or_review_at
  dataset_receipts[]
    provider, dataset, symbol_or_scope, request_checksum
    requested_at, received_at, available_at, coverage_start, coverage_end
    raw_sha256, normalized_sha256, parser_version, license_ref
  reconciliations[]
    primary_receipt, secondary_receipt, fields, tolerance
    max_difference, outcome, exclusion_reason
  universe_snapshot
    as_of, source_revision, members_sha256, reconstruction_version
  readiness
    eligible_symbols, blocked_symbols, bootstrap_progress, blocking_reasons[]
```

Manifest 和 receipt 只追加，不原地修改。新的解析器、条款版本或来源切换都创建新 manifest；旧的决策继续引用旧 manifest，保证历史可复现。

## 7. 授权与用户确认

默认正式授权集合为 7 项：

1. `alpaca_sip/us_equity_daily_bars`：`live_decision`、`historical_backtest`、`raw_storage`、`derived_storage`；
2. `twelve_data_bars/us_equity_daily_bars`：`live_decision`、`historical_backtest`、`raw_storage`、`derived_storage`；
3. `alpaca_corporate_actions/us_equity_corporate_actions`：`live_decision`、`historical_backtest`、`raw_storage`；
4. `nasdaq_trader/us_equity_listings`：`live_decision`、`historical_backtest`、`raw_storage`；
5. `sec_edgar/company_facts`：`live_decision`、`historical_backtest`、`raw_storage`；
6. `wikimedia_sp500/historical_membership`：`live_decision`、`historical_backtest`、`raw_storage`；
7. `us_treasury/daily_rates`：`live_decision`、`historical_backtest`、`raw_storage`。

用户必须逐项看到来源、数据集、用途、条款链接、抓取文档哈希和确认时间，并主动确认。系统可以验证技术配置与文档一致性，但不能自动写入“用户已获许可”。未确认项为 `license_missing`，只阻断依赖该数据集的正式结果。

Alpaca 派生的 SPY RV20 继承 `alpaca_sip` 的 `derived_storage` 权限，不创建虚构的新供应商授权。条款更新、账户套餐变化或文档哈希变化会把对应授权标为 `reauthorization_required`。

## 8. 免费额度引导与断点续传

10 年、正式股票池和持仓扩展的历史数据不要求一天完成。引导流程为：

```text
DISCOVER_SCOPE
  -> QUEUED
  -> FETCHING_PRIMARY
  -> FETCHING_SECONDARY
  -> RECONCILING
  -> READY
```

每个股票/区间任务还有 `RATE_LIMITED`、`RETRYABLE_FAILED`、`BLOCKED` 状态。任务键为 provider、dataset、symbol、start、end、parameters 和 parser version 的 checksum。

- 队列优先级：当前持仓 > 今日决策候选 > 正式前 60 > 历史退市/变更成员；
- 每个成功分片原子写入 receipt、原始证据和进度，再确认额度消费；
- 重启后只执行没有成功 receipt 的 checksum；
- 当日额度用尽时保存 reset/retry 时间，并在下一窗口自动继续；
- 新 manifest 只有在所需数据通过核验后才成为 active；旧 active manifest 不被半成品覆盖；
- 首次没有 active manifest 时，页面显示“正在建立正式历史证据 X/Y、下一次继续时间、当前阻断范围”，不显示 Demo 或空白；
- 引导进行中允许已合格股票先生成正式结果，未合格股票单独隔离。

## 9. 双源核验与失败关闭

### 9.1 行情容差

同一交易日先统一币种、时区、拆股语义和价格精度，再比较：

- OHLC 绝对差和相对差均在 `max(0.01 USD, 10 bps)` 内；
- 成交量相对差默认不超过 5%，但供应商口径不一致时必须由字段合同显式放宽，不能临时改阈值；
- 连续两次抓取仍超过容差时，该股票进入 `evidence_mismatch`，不得进入正式因子或建议；
- 辅助来源不能自动覆盖主来源；允许的修复只能是重新抓取、应用已确认公司行为或人工登记有证据的口径差异。

### 9.2 统一原因码

| 原因码 | 含义 | 产品动作 |
|---|---|---|
| `license_missing` | 未完成用途授权确认 | 显示需确认的来源和用途，禁止依赖项正式化 |
| `reauthorization_required` | 条款或套餐发生变化 | 保留旧快照，暂停新快照晋级 |
| `rate_limited` | 免费额度或速率暂时耗尽 | 显示重试时间，自动续传 |
| `bootstrap_in_progress` | 历史证据尚在建立 | 显示 X/Y 进度和已可用范围 |
| `provider_unavailable` | 网络、服务或凭证故障 | 保留最后合格快照并显示年龄 |
| `schema_changed` | 响应结构与解析合同不符 | 隔离新数据，保留旧快照 |
| `evidence_mismatch` | 主辅证据超过容差 | 仅阻断相关股票/日期 |
| `point_in_time_incomplete` | 无法证明历史时点可见性 | 禁止相关因子、回测或股票正式化 |

任何原因都不得触发 Demo。只有 `READY` receipt 可以进入 active manifest。

## 10. 产品语义

- 顶部数据状态显示“正式证据可用”“正在补齐”“需授权”“部分股票隔离”或“使用最后合格快照”，不使用笼统的“不可用”；
- 每个决策显示 `as_of`、最后交易日、active manifest ID、主证据、核验来源、快照年龄和被隔离的数据；
- `SPY RV20` 明确显示为历史实现波动率，不与期权隐含波动率混称；
- 引导和限流不能清空历史报告、今日决策或账户持仓；
- 如果只有部分股票合格，优先展示合格结果，隔离股票显示具体原因与下一步；
- 所有页面引用同一 Decision Snapshot 和 Authority Manifest，禁止页面独立计算冲突结论。

## 11. 兼容、迁移与清理

1. 新表和字段先以向后兼容方式加入；旧决策继续读取其原 manifest；
2. 生成新授权清单，不把旧 Massive/Cboe/FRED grant 自动映射为新来源；
3. Treasury 与 RV20 先以并行影子计算验证，再切换正式字段和界面文案；
4. Wikimedia 重建的股票池通过历史快照一致性测试后替换旧 GitHub CSV；
5. Twelve Data 队列先补当前持仓和近期决策，再补 10 年全量历史；
6. 新 manifest 达到正式门槛后原子切换 active pointer；
7. 旧 Massive、Cboe、FRED 数据保留为历史审计工件，不进入新决策；
8. 回滚只切回前一个合格 active manifest，不把半成品提升为正式证据。

## 12. TDD 与真实验收

### 12.1 单元测试

- 每个来源的成功、限流、鉴权失败、结构变化、空结果和时间语义；
- Twelve Data 请求 checksum、端点 credit cost、8 credits/min 与 800 credits/day 预算、跨日恢复和优先级；
- Treasury XML 字段映射、缺失期限和修订版本；
- RV20 年化公式、252 日百分位、无未来数据和不足样本；
- Wikimedia revision 固定、变更倒推、代码变更、重复事件和不连续历史；
- 授权范围、条款哈希变化和重新确认；
- 公司行为交叉核验、价格容差与单股隔离。

### 12.2 集成测试

- 从 provider receipt 到 active manifest、因子、回测和 Decision Snapshot 的完整谱系；
- 首次引导、中断、重启、额度耗尽、恢复和原子切换；
- 旧 active manifest 在新引导失败时保持可读；
- 持仓池外股票进入行情、新闻、SEC 和今日决策；
- Massive、Cboe、FRED 不出现在新正式 manifest；
- API 和 UI 对 8 个原因码的文案、状态和下一步一致。

### 12.3 真实验收门槛

只有以下证据全部成立才能宣称本设计可用：

1. 后端全量测试、前端测试、类型检查、生产构建和 E2E 全部通过；
2. 使用本机真实配置完成无密钥回显的 provider smoke；
3. 在全新 runtime 上完成迁移、启动、授权确认、引导恢复和至少一只股票的完整正式链路；
4. 使用历史某日证明股票池、SEC 可见时间、公司行为和价格均没有未来数据；
5. 对同一只股票生成可追溯到 receipt、manifest、因子、回测和 decision 的证据链；
6. Twelve Data 当日额度耗尽时真实显示 `rate_limited` 并可在下一窗口续传；
7. 运行 secret scan，日志、测试工件、Git diff 和提交历史不包含密钥；
8. 浏览器逐页检查首页、今日决策、公司详情、持仓、新闻、筛选、因子研究和 AI 投研没有 Demo、空白或冲突结论。

如果免费额度导致 10 年全量引导尚未完成，只能报告精确进度和已验收范围，不能宣称全产品正式历史已经就绪。

## 13. 实施边界与完成定义

实施按以下顺序进行：

1. 授权模型、原因码和 manifest schema；
2. Twelve Data 持久额度、日线核验和断点续传；
3. Treasury XML 与 RV20；
4. Wikimedia 点时股票池；
5. 公司行为与持仓池外路径；
6. 迁移、状态 API 和统一界面；
7. 全量测试、真实引导、浏览器验收和密钥扫描。

完成定义不是“代码已写”或“测试用了 mock”，而是：用户逐项完成授权确认，真实数据链可以在免费额度下续传，至少一个 active formal manifest 能驱动真实因子、回测和今日决策，失败时保留最后合格快照且原因准确，所有正式结果都能反向追溯，系统始终不自动下单。

## 14. 已确定决策

- 选择免费授权数据链，不要求购买 Alpaca 实时 SIP；
- 正式刷新使用已完成交易日，不依赖盘中实时行情；
- Alpaca 为行情主证据，Twelve Data 为辅助证据；
- Massive、Cboe、FRED 退出默认正式链；
- Cboe VIX 替换为 Alpaca SPY RV20，并改变名称和评分语义；
- FRED 替换为美国财政部 3M/10Y XML；
- 旧 S&P 500 CSV 替换为 Wikimedia 固定修订版点时重建；
- 用户持仓自动加入正式补数、新闻、SEC 和今日决策；
- 免费额度引导允许跨日，默认优先持仓；
- 最后合格快照在新引导失败或限流时继续可用；
- 授权确认必须由用户逐项完成，系统不代签；
- 所有错误失败关闭且不回退 Demo；
- 产品继续输出人工可执行建议，但永不自动下单。
