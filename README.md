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
- 确定性的离线测试数据，以及 Alpaca SIP、Massive、Nasdaq Trader、SEC EDGAR、Wikimedia 历史成员和 U.S. Treasury 组成的正式授权数据链路；
- 完整筛选股票池的分层行情监控、来源健康状态、降级行情和风险提醒，榜单分数仍只由已确认的日线快照决定。
- 本机常驻研究运行：按 XNYS 收盘后执行原子 LIVE 刷新，保存十年 Alpaca SIP 原始 VWAP 收据、最近两年 Massive 独立行情核验、Alpaca 公司行动与 SEC 点时四因子候选，运行前后在线备份，并在“更多”页展示真实证据和自然成熟度。

系统不连接券商，不自动下单，也不承诺收益。正式 LIVE 要求账户能读取已结束且距当前至少 15 分钟的 Alpaca SIP 历史日线、Massive 最近两年独立股票核验、Alpaca 公司行动、SEC 点时事实、Nasdaq 当前上市身份、Wikimedia 历史成员版本和 U.S. Treasury 利率，并为每个数据集保存有效的私人研究用途授权。Alpaca Basic 的实时 SIP 限制不要求本项目付费升级；系统在收盘后等待该 15 分钟历史窗口，窗口内的拒绝会标记为可重试，而不冒充永久权限缺失。Massive 免费范围不能冒充十年历史副源；拆股候选在配置 Twelve Data 时会追加原始/拆股调整核验，未通过的股票单独隔离。缺失时正式刷新会结构化失败并保留上一份完整快照，不会用 IEX、Yahoo、Demo 或中性值补成成功。用于客户展示、私募或其他商业用途前，必须重新确认并采购相应的数据展示、再分发和专业使用授权。

新闻和新闻 AI 同样是只读研究证据：它们不会改写四组因子、筛股排名、目标仓位、信号或订单。零新闻在股票池已检查完成时是有效结果；来源失败时页面保留上一批事件并明确显示部分可用或陈旧状态。

策略研究页先展示 `blocked`、`unvalidated`、`research_only` 或 `paper_ready` 证据，再展示收益曲线。这些是可审计验证状态，不是产品模式：只有数据权威、正式回测、固定门槛、账户/IPS 和策略激活全部成立时，统一决策才可进入 `manual_actionable`；其他状态会列出真实缺口。Price Baseline V2 与首页的当前四因子筛选是两套独立研究路径；任何状态都不承诺收益，系统没有下单 API。

新的“因子研究与策略晋级”链路不会让 Agent 直接预测价格或改写风险规则。Agent 只在开发区间提出严格 JSON 因子；固定 Judge 独占最终 252 个 XNYS 交易日并计入所有尝试，候选策略再经过 5 个固定执行/成本场景和 12 项门槛。人工启用或回滚请求都必须等待下一次成功 LIVE 刷新原子发布；失败继续服务上一套完整快照、筛选、Today 决策和正式策略。

研究页的“因子发现”会一次性预注册十个公开证据候选：12-1/6-1 动量、短期反转、低波动、低绝对 Beta、波动调整动量、两项 SEC 质量因子和两项 SEC 估值因子。每个候选先在 1260 个开发交易日上完成 purged walk-forward，再由固定 Judge 单独打开 252 日因子留出集；因子与策略之间保留 60 日结果隔离，机械组合只使用通过 Judge 的因子，按因子家族等权且至少需要三个家族，绝不搜索历史收益最高的权重。组合随后作为 challenger 在另一段从未用于选因子或定权的 252 日外层留出集上运行正式五场景回测。`通过` 表示单因子门禁通过，`拒绝` 表示数据充分但统计/稳健性门禁失败，`阻断` 表示历史或数据证据不足，`执行失败` 才是可重试的系统故障；即使 challenger 通过，也只进入候选/影子链路，不会自动激活或下单。可用 `scripts/verify-ten-factor-discovery.py --runtime <运行目录> --output <报告文件>` 对指定运行库做只读验收；`blocked` 是诚实结果，不等同于功能成功或因子有效。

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

## macOS 桌面版

Apple Silicon 私人测试版会把 React、Core 与隔离 Agent 一起打入 Northstar.app，不要求接收者安装 Python、Node.js 或源码。每位用户在首次引导中填写自己的数据源和模型凭据：普通配置写入本机 SQLite，密钥写入 macOS 钥匙串。关闭窗口只隐藏界面，菜单栏继续显示真实任务状态；“完全退出”才停止本机进程。

当前测试包采用本机临时签名，按约定暂不包含 Apple Developer ID 公证。安装、SHA-256 核对、首次放行、升级和卸载见 [macOS 安装与升级](docs/desktop-installation.md)，本机数据、外发请求、模型同意和诊断边界见 [桌面版隐私与数据边界](docs/desktop-privacy-and-data.md)。

个人长期运行不需要同时启动 Vite：先执行 `npm --prefix frontend run build`，再按[本机常驻运行](docs/operations/local-runtime.md)安装两个 launchd 任务。FastAPI 会直接服务 `frontend/dist`，调度器每 15 分钟检查一次是否有到期交易日，但同一 XNYS session 只会成功执行一次。

网页默认读取正式 LIVE，并可打开“数据源”查看配置、最近成功时间和真实阻断原因。首次正式刷新会下载十年 Alpaca SIP 主日线、最近两年 Massive 核验日线、公司行动、上市名单、历史成员、Treasury 利率和 SEC 点时基本面，可能需要较长时间；失败时不会删除上一份有效快照。命令行也可执行 `make live`。演示数据只用于显式开发与离线回归，不是 LIVE 兜底。

正式 LIVE 不是零密钥模式：必须配置可访问延迟历史 SIP 的 Alpaca 凭据、Massive key 和 SEC User-Agent，并完成逐数据集许可声明与用途授权。Nasdaq、Wikimedia 与 U.S. Treasury 无需 API key，但仍需登记已核对的使用权限。Alpaca Basic 可用于收盘至少 15 分钟后的这条历史日线链路，不需为本项目购买实时 SIP；Alpaca IEX、Finnhub 与 Twelve Data 只服务盘中观察、报价补充或拆股候选核验，不能替代正式日线证据。源码运行的密钥仅保存在本机 `.env`；桌面版密钥保存在 macOS 钥匙串。详细配置和验收命令见 [运行与维护](docs/operations.md)。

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
- [macOS 安装与升级](docs/desktop-installation.md)
- [桌面版隐私与数据边界](docs/desktop-privacy-and-data.md)
