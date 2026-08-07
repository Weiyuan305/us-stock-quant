# Northstar 多数据源与实时监控设计

**状态：** 已口头确认，待书面审阅

**日期：** 2026-08-07

**适用范围：** `us-stock-quant` 个人研究版

## 1. 背景

Northstar 当前已经能够使用 Yahoo Finance 免费网络数据生成 60 只美股的日线、当前基本面、市场序列和选股结果。实际运行已经产生 `live-2026-08-06-20d060b5da` 快照，60/60 只股票可用、0 只排除。

单一 Yahoo 数据源存在三个问题：免费接口可能限流或改变返回结构；当前基本面不适合历史时点回测；盘中报价没有明确的交易所覆盖和延迟状态。因此本设计把不同数据职责交给独立来源，并增加只用于观察与风险提醒的实时监控层。

## 2. 已确认决策

- 采用分层多数据源方案，不建立新的单一供应商依赖。
- 日线收盘数据驱动因子、排名、组合建议和回测。
- 实时报价只更新持仓、Top 20、盈亏、权重漂移和风险提醒，不改变日线排名。
- 允许注册 Alpaca 与 Twelve Data 两个免费账户。
- 密钥只保存在后端本机环境变量，不进入浏览器、数据库、日志或 Git。
- 这一阶段仍是个人研究产品，不自动下单，不宣称适用于商业市场数据分发。
- 免费实时数据不是完整 SIP 全市场行情；以后进入私募商业运营时必须更换为具有商业授权的行情方案。

## 3. 目标

1. 用独立官方或可审计来源分别提供股票池、日线、基本面、利率和实时观察数据。
2. 让任一来源故障时可以按职责降级，同时不产生来源不明的信号。
3. 为持仓与 Top 20 提供最多 30 只股票的实时或明确标记的轮询行情。
4. 所有页面显示来源、市场时间、接收时间、延迟状态和数据健康状态。
5. 保持当前领域核心与数据供应商解耦，未来能单独替换为商业 SIP、商业基本面或券商数据。

## 4. 非目标

- 不在盘中重新计算综合因子或股票排名。
- 不构建分钟级、高频或盘口策略。
- 不接入券商交易、订单或资金账户。
- 不做 iPhone 推送通知；本阶段只做网页内提醒。
- 不购买或模拟完整 SIP 行情。
- 不增加新闻情绪、社交媒体或分析师情绪因子。
- 不把本阶段的 60 只研究股票立即扩大为全部美股筛选。
- 不长期存储逐笔成交或完整实时流。

## 5. 数据源职责

| 数据源 | 职责 | 认证 | 更新频率 | 关键边界 |
| --- | --- | --- | --- | --- |
| Nasdaq Trader Symbol Directory | 校验当前 60 只研究股票的上市状态、名称、交易所和测试证券标记 | 无 | 每个交易日 | 只校验与维护研究股票池，本阶段不直接扩展为全市场筛选 |
| Yahoo Finance / yfinance | 复权日线、成交量、SPY、QQQ、VIX；历史主源 | 无 | 每个完成交易日 | 免费接口可能限流；当前基本面不再作为正式质量与估值主源 |
| SEC EDGAR Company Facts | 财报事实、披露时间和历史可得性 | 无，必须声明 User-Agent | 财报披露后刷新 | XBRL 标签存在公司差异；缺失时不能静默使用未来数据 |
| U.S. Treasury | 官方国债收益率曲线和短期无风险利率 | 无 | 每个工作日 | 是日频宏观数据，不是盘中交易报价 |
| Alpaca Basic | 持仓和 Top 20 的主要实时 IEX 报价 | 免费 API Key + Secret | 交易时段 WebSocket | 免费层仅 IEX、最多 30 个 WebSocket 标的，不等于完整 SIP |
| Twelve Data Basic | Alpaca 缺失、断线或异常时的 REST 备用报价和最近收盘交叉校验 | 免费 API Key | 按需轮询 | 免费额度按账户当时规则执行；本设计按 8 credits/分钟、800/天预算，不依赖免费 WebSocket |

官方参考：

- [Nasdaq Trader Symbol Directory](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs)
- [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
- [SEC 自动访问要求](https://www.sec.gov/about/webmaster-frequently-asked-questions)
- [U.S. Treasury Daily Interest Rate Feed](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed)
- [Alpaca Market Data Plans](https://docs.alpaca.markets/us/docs/about-market-data-api)
- [Twelve Data Pricing](https://twelvedata.com/pricing)

## 6. 架构边界

### 6.1 供应商端口

领域与应用层只依赖以下端口，不导入供应商 SDK：

- `UniverseProvider`：返回标准化证券目录和上市状态。
- `DailyBarProvider`：返回日线 OHLCV、复权收盘和公司行动元数据。
- `FundamentalProvider`：返回带 `filed_at` 和 `available_at` 的标准化财报事实。
- `MacroRateProvider`：返回期限、利率、观测日和公布时间。
- `RealtimeQuoteProvider`：订阅或查询标准化报价。
- `QuoteFallbackProvider`：在主实时源不可用时按额度查询备用报价。

每个适配器只负责请求、供应商错误映射和字段标准化；跨来源选择、校验、降级和快照提升由应用服务负责。

### 6.2 应用组件

- `DailySnapshotCoordinator`：编排股票池、日线、SEC 和 Treasury 刷新，完成校验后原子提升快照。
- `FundamentalNormalizer`：把 SEC XBRL 事实转换为质量与估值输入，保留原始标签、表单、期间和披露日期。
- `MarketDataReconciler`：比较 Yahoo 最近收盘与 Twelve Data 最近收盘，输出通过、待核验或隔离结果。
- `QuoteHub`：管理 Alpaca 连接、订阅集合、标准化、最新报价缓存和前端广播。
- `MonitoringUniverseService`：根据持仓、组合权重、Top 20 和订阅上限生成监控集合。
- `ProviderHealthService`：统一汇总配置、连通性、额度、最后成功时间、错误和降级状态。
- `RiskAlertService`：根据实时价格生成观察性提醒；不写入选股或回测输入。

### 6.3 现有组件调整

当前 `DataService` 同时承担演示、网络下载、校验、快照和读取职责，已经超过单一职责边界。实施时只做与本功能直接相关的拆分：

- `DataService` 保留快照查询和兼容入口。
- 新的协调器负责多源刷新。
- 现有 `YahooProvider` 继续作为 `DailyBarProvider`。
- 已有 `Sp500Provider` 保留为历史成员研究参考，不与 Nasdaq 当前目录混为一个定义。

## 7. 标准数据契约

### 7.1 日线

每条日线至少包含：

```text
session, ticker, open, high, low, close, adjusted_close, volume,
provider, source_timestamp, fetched_at, snapshot_id
```

### 7.2 基本面

每条 SEC 事实至少包含：

```text
ticker, cik, taxonomy, tag, value, unit,
period_start, period_end, fiscal_year, fiscal_period,
form, filed_at, accession_number, available_at, provider
```

正式因子只使用 `available_at <= decision_time` 的事实。当前质量与估值指标按可获得数据计算：

- ROE：最近四个季度净利润 / 平均股东权益。
- 净利率：最近四个季度净利润 / 营业收入。
- 自由现金流：经营现金流减资本开支。
- 自由现金流率：自由现金流 / 营业收入。
- 债务权益比：有息债务 / 股东权益；缺少稳定债务标签时保持缺失。
- 盈利收益率：最近四季度净利润 / 当前市值。
- 自由现金流收益率：最近四季度自由现金流 / 当前市值。

不同公司标签映射必须显式记录覆盖率，不能用零填充缺失财务事实。

### 7.3 实时报价

```text
ticker, price, bid, ask, last_size,
market_timestamp, received_at, provider, feed,
latency_state, market_session
```

`latency_state` 只能为 `realtime`、`delayed`、`stale` 或 `unavailable`。休市时单独显示 `market_session=closed` 和最后交易时间，不把正常休市误判为数据故障。

## 8. 日线刷新流程

1. Nasdaq Trader 校验当前 60 只研究证券仍然有效，排除测试证券和明确失效证券。
2. Yahoo 下载日线、SPY、QQQ 和 VIX；缺少至少 252 个交易日的股票被单独隔离。
3. SEC 下载或增量更新 60 只股票的 Company Facts，按 CIK 和披露时间标准化。
4. Treasury 下载当年收益率曲线，提取短期无风险利率和 10 年期利率。
5. Twelve Data 校验最新收盘；只在日线刷新末尾调用，避免浪费实时额度。
6. 数据质量检查通过后，在暂存目录写入 Parquet 和清单，再原子提升为新的 `live` 快照。
7. 只有成功提升的快照才能生成选股、组合建议、回测或实验。

Yahoo 与 Twelve Data 最近收盘价偏差超过 `max(0.5%, 0.05 USD)` 时，该股票标记为 `pending_review`，不进入当日新信号。阈值作为具名策略配置写入快照清单，不能隐藏在适配器代码中。

Twelve Data 校验按每分钟最多 8 个股票节流，60 只股票最多分 8 轮完成，整体超时为 12 分钟。如果密钥未配置，快照记录 `crosscheck_status=unconfigured` 并标记为 `partial`；价格研究仍可运行，但页面必须显示尚未完成第二来源校验。

## 9. 实时监控流程

### 9.1 订阅集合

监控优先级固定为：

1. 当前持仓，按组合权重从高到低。
2. Top 20 中尚未出现的股票，按综合排名从高到低。
3. 去重后由 Alpaca 订阅前 30 只。

如果持仓超过 30 只，前 30 只按 Alpaca WebSocket 监控；其余持仓进入 Twelve Data 轮询队列，并明确标记 `polling`。备用轮询必须遵守免费额度，不承诺所有溢出股票秒级更新。

### 9.2 主备切换

- Alpaca 报价正常且市场时间不超过 15 秒：标记 `realtime`。
- Alpaca 单只股票超过 15 秒没有更新且市场处于正常交易时段：对该股票安排 Twelve Data 查询。
- Twelve Data 返回后，报价保留 `provider=twelve-data`，不得伪装成 Alpaca。
- 两个来源同时不可用：保留最后报价，超过 15 分钟标记 `stale`，停止产生新提醒。
- Alpaca 连接断开使用指数退避重连；重连过程中不重复建立并发订阅。

实时风险提醒只在美东常规交易时段 `09:30–16:00` 运行。盘前和盘后可以显示明确标记的报价，但本阶段不触发价格风险提醒。默认观察阈值为：当日跌幅不高于 `-3%`、相对前收盘的绝对偏离超过该股票 20 日波动率的 2 倍、或持仓权重偏离日线目标权重超过 2 个百分点。阈值写入具名配置并随提醒保存，只产生观察提示，不产生交易指令。

### 9.3 广播

后端提供统一 WebSocket：

```text
GET /api/v1/providers/status
GET /api/v1/quotes?symbols=AAPL,MSFT
WS  /api/v1/quotes/stream
GET /api/v1/alerts
```

浏览器、未来 iPhone 和 macOS 客户端都只连接 Northstar 后端，不直接持有供应商密钥或连接供应商 WebSocket。

## 10. 存储与可追溯性

- 日线、基本面、股票池和宏观数据继续使用不可变快照与清单。
- 每个数据集记录供应商、请求范围、抓取时间、行数、校验值、排除和版本。
- 实时报价使用可覆盖的 `latest_quotes` 缓存，只保存每只股票最新状态，不作为回测数据。
- `market_alerts` 追加保存触发条件、报价来源、市场时间、接收时间和解除时间。
- 不保存完整逐笔行情，避免不必要的存储、授权和回测污染。
- 研究实验和信号继续引用日线快照 ID；不允许引用 `latest_quotes`。

## 11. 数据状态与错误处理

| 情况 | 行为 |
| --- | --- |
| Yahoo 日线失败 | 保留上一份有效日线快照，不生成新排名 |
| Nasdaq 校验失败 | 使用上一份已验证证券目录并显示目录日期；超过 3 个交易日阻止新快照 |
| SEC 失败或单项缺失 | 价格类因子可查看；受影响的质量与估值字段保持缺失，不用 Yahoo 当前基本面静默替代 |
| Treasury 失败 | 显示最后有效利率与日期；超过 3 个工作日将宏观状态标记为 stale |
| Alpaca 断线 | 自动重连并按额度启用 Twelve Data |
| Twelve Data 同时不可用 | 显示最后报价与 stale 状态，停止新实时提醒 |
| 单只股票异常 | 只隔离该股票，其他股票继续刷新 |
| 跨源偏差超阈值 | 标记 pending_review，不生成该股票的新日线信号 |
| Alpaca 或 Twelve Data 密钥未配置 | 日线研究仍可运行；缺少 Twelve Data 时快照标记 partial，实时区域显示未配置引导，不返回全页错误 |
| SEC_USER_AGENT 未配置 | 不请求 SEC；质量与估值覆盖标记为 unavailable，价格类研究继续运行 |

供应商错误统一映射为 `authentication`、`rate_limited`、`network`、`schema_changed`、`license` 和 `unavailable`，并标注是否可重试。API 和 UI 不显示堆栈或密钥片段。

## 12. 网页设计

### 12.1 今日页

首页仍以市场环境、今日行动、Top 20 和组合风险为主。新增紧凑的“实时监控”区域，位于今日行动与 Top 20 之后：

- 当前持仓实时价格和当日盈亏。
- Top 20 中出现明显波动的股票。
- 最重要的风险提醒，默认最多 5 条，可展开。
- 数据源、市场时间、延迟状态和最后更新时间。

### 12.2 筛股页

- 综合得分、排名和纳入原因固定引用日线快照。
- 实时涨跌只作为观察列，不参与排序的默认定义，也不改写得分。
- 明确显示“排名截至 YYYY-MM-DD 收盘”。

### 12.3 个股页

- 标题区域增加实时价、当日涨跌、来源、延迟状态和更新时间。
- K 线继续使用可复现的日线数据，不把实时报价拼成未完成日 K。

### 12.4 组合页

- 增加实时市值、当日盈亏、权重漂移和集中度变化。
- 调仓建议仍引用日线目标权重，不因单个实时报价自动产生交易指令。

### 12.5 研究页与数据健康

- 研究页不加入跳动报价，保持回测、因子和实验结果稳定。
- 点击顶部数据状态标签打开统一健康面板，展示各来源配置、状态、额度、最后成功时间和错误。
- 密钥未配置时提供官方注册链接和本机配置说明，不提供浏览器存储密钥的表单。

实时变化使用轻微过渡，不做红绿闪烁；涨跌同时使用图标、文字和颜色，保持当前 Apple 风格与无障碍语义。

## 13. 安全与许可

环境变量：

```text
ALPACA_API_KEY
ALPACA_SECRET_KEY
TWELVE_DATA_API_KEY
SEC_USER_AGENT
```

- `.env.example` 只包含变量名和说明。
- 后端启动时只报告 `configured=true/false`，不回显值。
- 前端构建产物、API 响应、数据库、日志和异常中不得出现密钥。
- SEC 请求使用可联系的应用名称和联系邮箱，并限制在官方公平访问规则以下。
- 当前配置标记 `usage_tier=personal_research`。
- 免费 Alpaca、Twelve Data 和 Yahoo 数据不得被描述为可供私募客户分发的商业行情。
- 切换到商业模式前，系统必须要求配置明确支持商业使用的供应商和授权说明。

## 14. 测试策略

### 14.1 后端

- 每个适配器使用固定响应测试字段、时区、复权、空值、重复、分页和限流。
- 测试 Alpaca 断线、指数退避、恢复订阅和不重复连接。
- 测试 Twelve Data 降级、额度预算和双源同时失败。
- 测试跨来源价格偏差、过期时间戳、拆股异常和单股票隔离。
- 测试 SEC 标签映射、披露时间边界和 `available_at <= decision_time`。
- 测试实时报价不能改变筛股、回测、实验或信号结果。
- 真实网络冒烟测试默认跳过，只有显式启用并配置密钥时运行。

### 14.2 前端

- 覆盖 realtime、delayed、stale、unavailable 和 unconfigured 状态。
- 验证持仓和 Top 20 报价更新，筛股得分保持不变。
- 验证数据健康面板和缺少密钥的引导。
- 验证断线重连、降级来源标签和错误摘要。

### 14.3 端到端与安全

- Playwright 覆盖桌面与 iPhone 尺寸，无横向溢出或报价更新造成的布局跳动。
- 使用测试 WebSocket 驱动可重复的报价序列。
- 扫描前端构建产物、Git diff、日志和 SQLite，确认不存在测试密钥。
- 运行后端全量测试、Ruff、前端测试、TypeScript、生产构建和端到端测试。

## 15. 验收标准

- 60 只股票可以用 Nasdaq、Yahoo、SEC 和 Treasury 数据生成带完整来源清单的日线快照。
- 配置 Twelve Data 后，60 只股票的最近收盘在 12 分钟预算内完成校验；偏差超阈值的股票被明确隔离。
- 当前持仓和 Top 20 按优先级组成不超过 30 只的 Alpaca 实时订阅集合。
- Alpaca 故障时 Twelve Data 能按额度降级，页面立即显示来源变化。
- 所有报价都显示来源、市场时间、延迟状态和更新时间。
- 实时报价不会改变日线排名、历史回测或实验校验值。
- 任一数据源失败时不产生来源不明或时间不明的信号。
- 缺少密钥或 SEC User-Agent 时价格类日线研究仍能运行，快照和实时区域给出明确的 partial/unconfigured 提示。
- 密钥不存在于浏览器、API、数据库、日志和 Git。
- 全量测试、静态检查、生产构建和端到端测试通过。

## 16. 实施顺序

1. 配置、安全基线和供应商端口。
2. Nasdaq、SEC、Treasury 适配器及日线多源协调器。
3. Twelve Data 最近收盘校验和额度管理。
4. Alpaca QuoteHub、订阅优先级、缓存和降级。
5. 后端状态、报价、提醒与 WebSocket API。
6. 今日、筛股、个股、组合和数据健康界面。
7. 完整自动化验证与真实免费账户冒烟测试。

实施计划必须继续使用测试驱动方式，先写供应商契约和失败场景，再写生产适配器。
