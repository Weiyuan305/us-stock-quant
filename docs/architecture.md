# Northstar 架构

Northstar 是一个本地优先、研究优先的模块化单体。网页、API、量化领域核心和数据持久化边界清晰，未来 iPhone 与 macOS 客户端可以直接复用 `/api/v1`，而不用复制策略逻辑。

## 运行结构

```text
 React Web / future iOS / future macOS
                 │ HTTP + WebSocket
          typed /api/v1
                 │
 FastAPI routes + RunManager + QuoteHub
                 │
 application services (data, screen, portfolio, news, alerts)
                 │
 pure domain modules (factors, scoring, risk, backtest)
                 │
 SQLite metadata/latest quotes + immutable Parquet snapshots
                 │
 ┌──────────── daily snapshot ────────────┐  ┌── intraday ──┐
 Yahoo bars · Nasdaq listings · SEC facts   Alpaca IEX stream
 US Treasury · Massive/Twelve close check   Alpaca IEX · Finnhub streams
                                             Twelve REST fallback

 fixed slots / online incremental ──> nine news adapters
                 │
          NewsRunCoordinator
                 │
 source items ──> normalize / resolve / cluster / importance / optional AI
                 │
     versioned news events + audit state in SQLite
```

量化计算不依赖 FastAPI 或 React，可以由 CLI、测试、未来任务队列和原生客户端重复调用。`demo` 与 `live` 在数据库记录、快照目录、API 查询参数和信号清单中都有显式模式，不允许混算。

## 一致性与不可变性

- 数据先写临时快照，完成非空与文件校验后再原子提升；失败不会覆盖上一份有效快照。
- 筛选、回测、因子研究和信号通过快照 ID 与参数校验值复现。
- Price Baseline V2 把历史成员、复权价格、SPY/同期等权基准、成本敏感性和检查项绑定为不可变 `strategy_evidence`；研究页必须先展示证据状态，再展示绩效。
- 实验、信号、事后收益和研究备注具有 SQLite `UPDATE/DELETE` 禁止触发器；备注只能新增。
- 同一个快照和策略的并发筛选依靠幂等键收敛到同一记录。
- 后台运行失败以结构化错误保存，网页轮询不会把半成品显示为成功。

## 两条策略路径

`current-multifactor-v2` 服务当前截面筛选，使用动量、质量、估值和风险；它不是历史回测结果。`price-baseline-v2` 只使用当时可得的价格、成交量和版本化历史成员，负责验证时间顺序、双基准、成本与样本外表现。两者不能用同一个“分数”或绩效状态互相背书。

V2 回测完成后，应用把 `blocked`、`unvalidated`、`research_only`、`paper_ready` 之一连同检查与限制写入 SQLite。硬性失败阻断运行；缺少退市价格或成熟 LIVE 信号结果只允许研究；`paper_ready` 也只允许进入模拟观察。`LiveResearchRefreshService` 在候选 LIVE 快照提升后先生成筛选，再在一个数据库事务内幂等生成交易月末 `price-baseline-v2` 批次并结算到期的 1/5/20 日结果；任何一步失败都会回滚该事务并恢复上一份 active 快照。SQLite 中的 active 快照是读取的权威依据，`active.json` 只是可修复缓存，避免文件指针与数据库短暂不一致时读到未完成快照。信号基准价、结果、SPY 同期收益和结算快照只追加且不可修改。SEC 点时基本面仍是后续独立子系统。架构中没有订单仓储、券商执行端口或下单 API，策略状态不会触发交易。

## 两条数据时间线

`DailySnapshotCoordinator` 负责可复现的研究快照。Yahoo 提供复权日线，Nasdaq Trader 提供当前上市名单，SEC 提供带申报时间的可选基本面，美国财政部提供官方利率；Massive 优先批量校验最近完成交易日收盘，缺失部分再由 Twelve Data 补齐。只要关键日线失败，本次候选快照就不会提升；可选来源失败会记录为 `partial`，不会伪装为成功。

`QuoteHub` 负责易失的盘中观察。Alpaca 订阅优先的前 30 只，Finnhub 独立订阅其余最多 50 只；任一流断线不会取消另一条流，Twelve Data 只补没有可用流报价的代码。最新报价与风险提醒写入 SQLite，WebSocket 将同一标准合同推给网页和未来客户端。盘中行情不会写回日线因子或改动已发布排名，避免把不同可得时点的数据混为一谈。

`GET /api/v1/providers/status` 是唯一的数据源健康合同，只返回配置布尔值、状态、来源时间和安全说明，不返回密钥。`NORTHSTAR_E2E_QUOTES=1` 只用于自动化测试，正式容器在未显式设置时永远不会选择测试行情源。

## 新闻与事件边界

新闻中心以最新成功筛股股票池为覆盖边界；新股票池不可用时，明确回退到上一份成功版本。九个适配器只负责分页、游标、预算和来源错误，随后由确定性流水线完成结构校验、股票关联、聚类、事件分类和重要性计算。可安全摘取字段的逐条异常记录进入隔离区，整页结构异常则使该来源运行失败；同一事件的来源、版本、冲突标记、重要性贡献以及 AI 的模型/提示/输入事件版本均可追溯。

来源失败不会先清空事件：部分来源成功时运行是 `partial`，全部所选来源失败但仍有可用事件缓存时也保留旧事件并明确显示部分可用与陈旧时间。`symbols_checked` 表示来源实际检查过的股票数；已检查且没有命中新闻是成功的零结果，`symbols_pending` 才表示覆盖缺口。

`AIEnrichmentService` 只消费确定性事件并追加结构化分析。无模型、模型失败或返回结构错误都不会阻断基础事件；低置信度关联进入复核边界。新闻和新闻 AI 没有写入筛股、因子研究、排名、组合目标、信号或订单的端口，系统本身也没有券商订单表或执行服务。

本机状态保存在 `runtime/quant.sqlite3`，包含新闻来源、事件、游标、运行与隔离记录。GitHub Actions 只在运行间导入/导出脱敏的公开状态，并将 artifact 保留 30 天；它不包含私人持仓，也不会把云端状态同步回笔记本、iPhone 或未来 macOS 客户端。多设备同步仍是未实现能力。

## 客户端演进

网页桌面端使用今日决策、股票筛选、我的持仓、策略研究、新闻事件和 AI 投研六个一级入口。iPhone 保持“决策、筛选、持仓、研究、更多”五个底部入口，新闻事件与 AI 投研放在“更多”内；macOS 可以沿用顶部导航或改为侧栏。图表、风险解释、事件详情和研究清单都通过稳定数据合同传输，原生端只负责交互与展示。
