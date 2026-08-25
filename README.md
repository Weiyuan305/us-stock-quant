# Northstar · US Stock Quant

Northstar 是一个本地优先的美股选股、持仓诊断与策略研究工作台。第一版优先解决三个问题：今天应该关注哪些股票、已有持仓承担了什么风险、历史数据是否支持这套方法。

## 当前能力

- React 响应式网页，适配桌面、iPhone 尺寸和后续 macOS/iOS 客户端的信息结构；
- FastAPI `/api/v1` 接口与独立 Python 量化领域核心；
- 动量、质量、估值、风险四组因子和 Top 20 目标组合；
- 市场环境、持仓集中度、相关性、风险贡献和调仓建议；
- 固定 60 只研究池之外的真实美股持仓覆盖层：保存后独立同步身份、253 个有效交易日行情、可用基本面、持仓新闻与专项因子证据，不改变原筛股池及其排名；
- 月频 Price Baseline V2、SPY/同期等权双基准、15/30/50 bps 成本敏感性、不可变策略证据，以及自动闭合的 1/5/20 交易日 LIVE 观察结果；
- Agent 提案 + 固定 Judge 的因子晋级工作台：点时价格/SEC/新闻证据、purged walk-forward、隐藏 252 日留出集、试验惩罚和不可变因子版本；
- 固定五场景策略回测、12 项晋级门槛、人工启用、下一次 LIVE 刷新原子生效，以及可追溯回滚；
- Qlib 0.9.7 Alpha158 线性基线与 20 种子 LightGBM、Deflated Sharpe、PBO、真实成交校准、市场状态压力测试和按调仓批次累计的前瞻影子观察；
- 独立接入 TradingAgents 0.3.1 的“AI 投研”单股多智能体分析，原生报告不会改写量化评分或持仓决策；
- 新闻与事件中心覆盖完整筛股股票池，聚合九类免费来源并保留来源、版本、覆盖、隔离和重要性审计；
- 交易日八个美东固定时点、非交易日一次快照，以及 API 在线时按游标运行的有界增量采集；
- 确定性的离线演示数据，以及 Yahoo Finance、Nasdaq Trader、SEC EDGAR、美国财政部、Alpaca IEX、Finnhub、Twelve Data 与 Massive 组成的可审计免费数据链路；
- 完整筛选股票池的分层行情监控、来源健康状态、降级行情和风险提醒，榜单分数仍只由已确认的日线快照决定。
- 本机常驻研究运行：按 XNYS 收盘后执行原子 LIVE 刷新，保存 Alpaca SIP 原始 VWAP 收据、Alpaca/Massive 公司行动核验与 SEC 点时四因子候选，运行前后在线备份，并在“更多”页展示真实证据和自然成熟度。

系统不连接券商，不自动下单，也不承诺收益。当前免费数据配置仅面向个人研究，不能等同于全市场 SIP 行情；只有带申报/可得时间并进入冻结研究上下文的 SEC 事实可以参与正式历史验证，网页当前值不能回填历史。历史成分股参考仍可能缺少已退市证券的完整价格、公司行动或权威 VWAP；缺失时正式回测会结构化不可用，而不是合成成功。用于客户展示、私募或其他商业用途前，必须重新确认并采购相应的数据展示、再分发和专业使用授权。

新闻和新闻 AI 同样是只读研究证据：它们不会改写四组因子、筛股排名、目标仓位、信号或订单。零新闻在股票池已检查完成时是有效结果；来源失败时页面保留上一批事件并明确显示部分可用或陈旧状态。

策略研究页先展示 `blocked`、`unvalidated`、`research_only` 或 `paper_ready` 证据，再展示收益曲线。当前免费数据通常只能达到 `research_only`：固定历史成分减少但不能消除幸存者偏差，Yahoo 缺少许多已退市证券的完整历史价格，且 LIVE 信号结果尚未积累到模拟观察门槛。Price Baseline V2 与首页的当前四因子筛选是两套独立研究路径；任何状态都不承诺收益，系统没有下单 API。

新的“因子研究与策略晋级”链路不会让 Agent 直接预测价格或改写风险规则。Agent 只在开发区间提出严格 JSON 因子；固定 Judge 独占最终 252 个 XNYS 交易日并计入所有尝试，候选策略再经过 5 个固定执行/成本场景和 12 项门槛。人工启用或回滚请求都必须等待下一次成功 LIVE 刷新原子发布；失败继续服务上一套完整快照、筛选、Today 决策和正式策略。

研究总览的“资本参考”不会把 `paper_ready`、一次高 Sharpe 或 Agent 结论直接表述为可用策略。它还要求真实 Qlib 基线、所有持久化试验的 DSR/PBO、至少 30 笔绑定 LIVE 信号的人工成交样本、熊市/高波动/常态压力检查和按实际调仓频率自然积累的影子周期。实际数据来源必须逐项保存未过期的私人研究许可声明；API Key 不等于许可。任何缺口都会显示具体阻断原因，不用 demo、合成 VWAP、当前成分或手填回报补洞。

每次成功的 LIVE 日线刷新都会先生成筛选，再为已存在的月末 Price Baseline V2 信号补写真实到期的 1/5/20 交易日收益与同期 SPY 收益；只有刷新日恰为交易月末时才生成新的观察批次。缺少未来交易日、股票收盘价或 SPY 收盘价时保持待观察，不会使用当前价、日历日或 demo 数据补洞。至少 20 个独立月末批次完整获得 20 日结果前仍是 `research_only`，因此这个门槛需要自然积累约 20 个月，不能在安装当天被“补齐”。

## 本地环境

- Node.js 22 或更高版本
- Python 3.12（可选 Qlib 也要求使用受支持的 Python 版本）

```bash
cd /Users/weiyuan/jinrong/us-stock-quant
/Users/weiyuan/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 -m venv backend/.venv
make install
cp .env.example .env
make db-upgrade
make demo
make verify
```

启动两个终端：

```bash
make api
make web
```

然后打开 [http://127.0.0.1:5173](http://127.0.0.1:5173)。完整离线演示模式不依赖购买 API。

个人长期运行不需要同时启动 Vite：先执行 `npm --prefix frontend run build`，再按[本机常驻运行](docs/operations/local-runtime.md)安装两个 launchd 任务。FastAPI 会直接服务 `frontend/dist`，调度器每 15 分钟检查一次是否有到期交易日，但同一 XNYS session 只会成功执行一次。

网页默认读取真实免费行情，并可打开“数据源”查看每个来源的配置、时间和降级状态。首次刷新会下载多年日线、上市名单、利率和可选 SEC 基本面，可能需要数分钟；失败时不会删除上一份有效快照。命令行也可执行 `make live`。演示数据只作为显式选择的离线兜底。

完全零密钥时仍可使用 Yahoo、Nasdaq Trader、美国财政部构成的真实日线链路，离线演示需显式启用。Alpaca IEX 负责前 30 只，Finnhub 补充其余实时观察，Twelve Data 只补缺失报价，Massive 批量校验最近收盘；所有密钥只写入本地 `.env`。SEC 只要求在 `SEC_USER_AGENT` 中填写“应用名 联系邮箱”。详细配置和限流恢复见 [运行与维护](docs/operations.md)。

导入真实持仓时，固定 60 只股票继续复用已提升的 LIVE 快照；只有不在固定池中的有效美国上市代码才进入持仓覆盖层。覆盖层使用 Nasdaq Trader 验证上市身份，Yahoo 调整后日线为主、已配置 Massive 时作为历史行情降级来源，SEC EDGAR 基本面为可选证据。至少有 253 个有效交易日且因子覆盖达到 70% 才可能进入受约束目标组合；否则保留当前仓位并显示“专项复核”，不生成虚构的 `$0` 目标或自动退出。持仓和覆盖层快照只保存在本机，删除当前持仓后会从持仓新闻范围与今日决策中移除，但不会改写固定 60 的筛选结果。具体状态、重试和缓存规则见 [持仓外股票数据覆盖](docs/operations.md#持仓外股票数据覆盖)。

新闻中心的离线演示固定生成 6 条可追溯事件。live 模式可组合 Alpaca News、SEC、Finnhub、Marketaux、Alpha Vantage、GDELT、Yahoo News、Federal Reserve RSS 与 openFDA；前五个需配置（SEC 只需可联系的 User-Agent，其余四个需要免费 key/凭据），后四个无需 key。九源用途、环境变量、内部请求预算、固定/增量时间表、GitHub Actions 30 天脱敏状态和恢复步骤见 [新闻与事件中心配置](docs/operations.md#新闻与事件中心配置)，处理与许可边界见 [新闻数据方法](docs/data-methodology.md#新闻数据方法)。

“AI 投研”使用 `third_party/tradingagents` 中固定版本的原生 TradingAgents 引擎和独立 Python 环境。模型供应商、模型名称与 API key 继续按 TradingAgents 原生环境变量配置，Northstar 页面不接收或保存密钥。安装与状态检查见 [TradingAgents 独立环境](docs/operations.md#tradingagents-独立环境)。

## 数据原则

- `demo` 和 `live` 快照物理与逻辑隔离，不能混合生成排名或信号；
- 数据缺少 1–3 个交易日时只允许查看缓存，超过 3 个交易日则阻止研究运行；
- 单只股票异常只排除该股票并显示原因，不掩盖为有效数据；
- 新快照先写入暂存区，校验通过后原子提升，失败时保留上一份有效快照；
- 实时价格只更新观察与风险提示，不会在盘中悄悄重排已发布的选股结果；
- 实验、信号及其事后结果不可修改或删除，研究备注单独追加。
- 新闻来源、聚类事件和 AI 分析按版本追加；异常记录隔离，新闻域没有量化或下单写入口。

产品与技术设计见 [`docs/superpowers/specs/2026-08-06-us-stock-quant-mvp-design.md`](docs/superpowers/specs/2026-08-06-us-stock-quant-mvp-design.md)，逐项实现计划见 [`docs/superpowers/plans/2026-08-06-us-stock-quant-mvp.md`](docs/superpowers/plans/2026-08-06-us-stock-quant-mvp.md)。

新闻与事件中心设计见 [`docs/superpowers/specs/2026-08-07-news-event-center-design.md`](docs/superpowers/specs/2026-08-07-news-event-center-design.md)。

进一步说明：

- [系统架构](docs/architecture.md)
- [数据与量化方法](docs/data-methodology.md)
- [安装、运行与维护](docs/operations.md)
- [本机常驻运行](docs/operations/local-runtime.md)
- [正式市场证据](docs/operations/market-evidence.md)
- [备份与恢复演练](docs/operations/backup-restore.md)
