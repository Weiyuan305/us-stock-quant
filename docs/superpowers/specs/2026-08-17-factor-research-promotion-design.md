# Northstar 因子研究、组合回测与策略晋级设计

- 日期：2026-08-17
- 状态：已完成产品与技术设计确认，等待实施计划
- 适用项目：`us-stock-quant`
- 数据模式：仅 LIVE；旧 DEMO 数据不得进入本功能

## 1. 背景

Northstar 已经具备以下基础能力：

- 基于价格、成交量、质量、价值和风险因子的筛选与排名；
- IC、Rank IC、ICIR、分位数组合收益、覆盖率、换手率和方向稳定性分析；
- 使用历史股票池、月末信号、下一交易日复权开盘成交、现金和固定交易成本的组合回测；
- 开发区间、留出区间、Sharpe、Sortino、最大回撤、信息比率和双基准分析；
- 基于 LangGraph 的持久化 Agent Run、人工批准、恢复、取消和历史报告；
- AutoQuant 固定 Judge 中的 purged split、中性化、分位数分析、成本/延迟敏感性和 Deflated Sharpe；
- `/research` 中的 Agent 研究、研究记录、基础因子实验室与策略证据。

当前问题不是缺少更多因子名称，而是上述能力尚未形成一个统一、不可绕过、能影响正式今日决策且可安全回滚的研究闭环。现有 `FactorStudyORM` 只能保存宽松的 JSON 指标；`BacktestService` 仍以 `price-baseline-v2` 为硬编码策略；Agent 结果虽然可保存，但尚不能形成可比较、可晋级、可启用的策略版本。

本设计吸收以下成熟项目的方法，但不在一期引入第二套运行时：

- [Microsoft Qlib](https://github.com/microsoft/qlib)：训练/验证/测试隔离、信号记录、组合记录和可配置成交层；
- [Alphalens](https://github.com/quantopian/alphalens)：IC、分层收益、换手和分组因子 tear sheet；
- [QuantConnect LEAN](https://github.com/QuantConnect/Lean)：费用、滑点、订单状态和成交模型边界；
- [Microsoft RD-Agent](https://github.com/microsoft/RD-Agent)：Agent 提案、实现、固定评估和多轮反馈；
- 项目已内置的 AutoQuant：固定 Judge、试验记录、多重试验惩罚和受约束研究循环。

## 2. 目标

一期必须实现：

1. 将价格/成交量、市场、SEC 和新闻 AI 候选统一纳入 point-in-time 因子注册表；
2. 使用固定 Judge 生成不可变因子证据，并阻止当前数据回填历史；
3. 允许 Agent 研究因子公式、因子组合、权重、选股数量和调仓频率；
4. 保持账户现金、最大单股风险、成交量限制和其他硬风控不可被 Agent 修改；
5. 将策略候选编译为不可变策略版本，并运行现实组合回测；
6. 只有全部硬门槛通过后，才允许用户人工启用候选；
7. 启用和回滚只影响下一次成功 LIVE 决策刷新，不改写旧信号、旧报告或旧回测；
8. `/research` 提供研究总览、因子库、回测实验和策略版本四个稳定区域；
9. 所有运行状态、错误、限制和缺失值真实展示，不使用模拟进度、虚构指标或兜底演示数据。

## 3. 非目标

一期不实现：

- 券商连接、订单提交或自动交易；
- Agent 修改硬风控、Judge、最终留出集或数据切分；
- 直接采用 RD-Agent、LEAN、Backtrader、vectorbt 或 Qlib 作为正式运行时；
- 把无可靠 `filed_at` / `available_at` 的当前基本面回填进历史；
- 为缺失的 SEC 或新闻历史生成模拟值；
- 高频、分钟级或 tick 级策略；
- 使用最终留出集继续调参；
- 删除失败候选、失败回测或历史版本。

## 4. 已确认的产品边界

### 4.1 Agent 允许研究

- 因子公式；
- 因子方向、组合和权重；
- 选股数量；
- 调仓频率。

### 4.2 Agent 永远不能修改

- 账户现金约束；
- 最大单股仓位与风险预算；
- 最大成交量参与率；
- 最终留出集；
- purged split 和 embargo；
- 固定 Judge 规则与阈值；
- 正式策略启用权；
- 券商或订单执行接口。

### 4.3 数据范围

允许进入候选的数据包括价格、成交量、市场状态、SEC 文件和新闻 AI 结构化输出。只有能够证明历史可见时间并满足覆盖要求的数据才可晋级；证据不足的数据仍可显示在因子库中，但状态必须是“仅研究”“受限”或“已阻断”。

## 5. 总体架构

```mermaid
flowchart LR
    A["Point-in-time 数据\n价格/量·市场·SEC·新闻"] --> B["PointInTimePanelBuilder\n可见性与覆盖资格"]
    B --> C["AutoQuant Research Agent\n候选因子/权重/Top K/调仓频率"]
    C --> D["Fixed FactorJudge\n样本外·中性化·冗余·多重试验"]
    D --> E["StrategyCompiler\n不可变策略候选"]
    E --> F["PortfolioBacktester\n成交/成本/延迟/容量/基准"]
    F --> G["PromotionService\n最终检查与人工批准"]
    G --> H["Pending Activation\n等待成功 LIVE 刷新"]
    H --> I["ActiveStrategyResolver\n今日决策读取正式版本"]
    I --> J["Rollback Event\n恢复旧版本但不改历史"]
```

### 5.1 `PointInTimePanelBuilder`

职责：

- 将多来源数据转换为统一的 `(session, ticker, feature, observed_at)` 面板；
- 记录 `filed_at`、`available_at`、`published_at` 和来源健康证据；
- 拒绝 `observed_at > as_of`；
- 对新闻区分“来源健康且无新闻”和“来源失败导致未知”；
- 生成不可变数据 manifest、来源 checksum、覆盖报告和缺失分布；
- 缓存由相同数据与特征版本生成的面板。

### 5.2 `FactorJudge`

职责：

- 接收因子版本和 point-in-time 面板；
- 固定运行 IC、Rank IC、ICIR、分位数单调性、衰减、覆盖、换手和稳定性；
- 执行行业、市值和 Beta 中性化；
- 执行 purged walk-forward、embargo 和最终留出集；
- 计算与现有因子的冗余和消融增量；
- 计算多重试验调整和 Deflated Sharpe；
- 输出固定 gate code、状态、实际值、阈值和安全说明。

Judge 的数据切分、阈值和成本协议只能由版本化策略文件定义，不能由 API 请求、Agent 输出或前端控件传入。

### 5.3 `StrategyCompiler`

职责：

- 只接受合格或明确受限但可研究的因子版本；
- 规范化权重、方向、缺失值规则和组合构建参数；
- 保存选股数量和调仓频率；
- 绑定不可变硬风控版本；
- 生成策略内容 checksum；
- 相同父版本和相同内容返回同一策略版本，不创建重复候选。

### 5.4 `PortfolioBacktester`

职责：

- 泛化现有 `price-baseline-v2` 组合回测，不改变历史股票池、现金、净值和成交记录的基本模型；
- 根据信号时点只读取当日及以前的数据；
- 支持下一交易日开盘、下一交易日 VWAP、额外延迟一日；
- 支持手续费、买卖价差、滑点、市场冲击和 ADV 参与率；
- 支持整股、现金不足、缺失成交价和成交量超限拒绝；
- 保存 SPY、QQQ、同期等权股票池和当前正式策略基准；
- 分别保存全区间、滚动样本外、最终留出集和市场状态结果。

### 5.5 `PromotionService`

职责：

- 校验因子、策略、数据、Judge 和回测 checksum 尚未变化；
- 计算候选与当前正式版本的因子、权重、选股数、调仓频率、换手、持仓和现金差异；
- 区分硬失败与可人工确认的提示项；
- 保存人工批准或拒绝的追加式事件；
- 创建 pending activation；
- 在下一次成功 LIVE 刷新中原子生效；
- 创建可审计回滚请求和重新激活事件。

## 6. 数据模型

所有候选内容和证据为不可变记录；状态通过追加事件表示，避免覆盖历史。

### 6.1 `factor_versions`

| 字段 | 说明 |
|---|---|
| `id` | 内容寻址或 UUID 标识 |
| `name` / `family` | 稳定名称与因子族 |
| `source_dependencies_json` | 一个或多个 `price_volume`、`market`、`sec`、`news_ai` 依赖及其字段 |
| `expression_json` | 规范化公式或受限 recipe |
| `observation_policy_json` | 可见时间、缺失值与聚合规则 |
| `code_checksum` | 实现代码 checksum |
| `parent_factor_version_id` | 派生来源，可空 |
| `created_by_run_id` | Agent Run 或人工研究来源 |
| `created_at` | 创建时间 |

因子版本创建后不得修改。因子状态由最新合法 `factor_evaluations` 和事件派生。

### 6.2 `factor_evaluations`

| 字段 | 说明 |
|---|---|
| `id` | 评估身份 |
| `factor_version_id` | 被评估因子 |
| `context_snapshot_id` | 冻结研究上下文 |
| `data_manifest_checksum` | point-in-time 面板身份 |
| `judge_policy_version` | 固定 Judge 版本 |
| `metrics_json` | IC、衰减、中性化、覆盖、换手等严格 schema |
| `gates_json` | gate code、状态、实际值和阈值 |
| `artifacts_manifest_json` | 图表和明细文件及 checksum |
| `verdict` | `blocked`、`failed`、`limited`、`qualified` |
| `checksum` | 完整评估 checksum |
| `created_at` | 创建时间 |

### 6.3 `strategy_versions`

| 字段 | 说明 |
|---|---|
| `id` | 策略版本身份 |
| `parent_version_id` | 基于哪个正式或候选版本 |
| `target_size` | 选股数量 |
| `rebalance_rule` | 规范化调仓频率 |
| `hard_risk_policy_id` | 不可变硬风控版本 |
| `created_by_run_id` | Agent Run 来源 |
| `content_checksum` | 因子、权重和组合规则 checksum |
| `created_at` | 创建时间 |

### 6.4 `strategy_version_factors`

每行保存 `strategy_version_id`、`factor_version_id`、精确权重、方向、转换和缺失值处理。`(strategy_version_id, factor_version_id)` 唯一。

### 6.5 `backtest_scenarios`

现有 `backtests` 增加可空 `strategy_version_id`；旧记录保持空值并标为 legacy。每个回测通过 `backtest_scenarios` 保存执行协议、区间、折、成本、延迟、容量、结果和 checksum。现有 `backtest_equity` 与 `backtest_trades` 继续作为明细；拒绝订单增加结构化原因记录。

### 6.6 `strategy_version_events`

事件类型固定为：

- `created`
- `validation_started`
- `validation_failed`
- `shadow_started`
- `paper_ready`
- `activation_requested`
- `activated`
- `superseded`
- `rejected`
- `rollback_requested`
- `reactivated`

事件只能追加。界面展示的“候选、验证中、影子、可晋级、待生效、正式、已退役、已拒绝”均由事件流派生。

### 6.7 `strategy_activations` 与 `active_strategy`

`strategy_activations` 保存候选版本、被替代版本、批准记录、证据 checksum、生效快照、生效信号批次、回滚关系和状态。`active_strategy` 是按 `mode` 唯一的快速读取指针，并保存最后激活事件和乐观锁版本号。

现有 `signal_batches`、今日决策记录和后续投资简报增加可空 `strategy_version_id`。新记录必须非空；旧记录保留 null 并显示为 legacy，不伪造版本归属。

## 7. 固定晋级协议 v1

所有阈值保存为 `judge_policy_version`；未来只能发布新版本，不能重算并覆盖旧实验。

### 7.1 数据资格

| 数据类型 | 最低要求 |
|---|---|
| 价格、成交量、市场 | 5 年或 1,260 个交易日 |
| SEC 基本面 | 12 个季度，按 `filed_at` 生效 |
| 新闻 AI 因子 | 504 个交易日和 200 个独立事件簇 |
| 历史股票池 | 每个研究日具有当时真实成员关系 |
| 最终留出集 | 最近 252 个交易日，Agent 全程不可见 |
| 横截面覆盖 | 中位数不低于 80%，任一折不低于 70% |

新闻来源当天健康且没有匹配事件时，聚合值可按因子契约记为中性；来源失败、配额跳过或覆盖未知时必须记为缺失。

### 7.2 单因子门槛

- 20 日平均绝对 Rank IC 不低于 0.02；
- ICIR 不低于 0.30；
- 日度方向命中率不低于 55%；
- 因子版本必须预先声明主周期和预期方向；1、5、20、60 日中至少三个周期与预期方向一致，任何反向周期的绝对 Rank IC 必须低于 0.01；
- 五分位最高组减最低组的收益价差，在至少 60% 的 walk-forward 折及最终留出集与预期方向一致；
- 行业、市值、Beta 中性化后的主周期绝对 Rank IC 不低于 0.015，且方向不变；
- 与已有因子的最大 Rank 相关性不高于 0.85。

相关性高于 0.85 时，只有消融实验使成本后样本外 Sharpe 至少提升 0.10，才可保留。

### 7.3 策略候选门槛

- 最终留出集成本后 Sharpe 大于 0；
- 比当前正式策略最终留出集 Sharpe 至少高 0.10；
- 最终留出集净收益高于正式策略；
- 最大回撤相对正式策略恶化不超过 2 个百分点；
- 至少 60% 的 walk-forward 折成本后 Sharpe 高于正式策略，最差折完整展示；
- 30 bps 成本情景具有正信息比率；
- 50 bps 压力情景的最终留出集累计净收益不得为负，且不得触发硬风险预算；
- 额外延迟一个交易日后，相对正式策略的最终留出集累计超额收益仍必须大于 0；
- 盈亏平衡交易成本至少为基础成本两倍；
- 单笔模拟成交不超过股票 20 日 ADV 的 5%；
- 整股、现金和硬风控下仍能形成有效组合。

### 7.4 多重试验

- 每个候选计入试验总数；
- 失败记录不可删除；
- 相同因子族的小参数变化仍计为独立尝试；
- Deflated Sharpe 置信概率不低于 95%；
- 最终留出集只在候选完全锁定后运行一次；
- 查看最终留出结果后发生任何策略内容变化，必须创建新研究代际并更换留出区间。

### 7.5 硬门槛与提示项

不可人工绕过：未来信息、数据可见时间、最终留出隔离、历史股票池、因子和策略晋级阈值、固定 Judge、硬风控、可复现性和 checksum。

允许人工确认后继续：LIVE 影子观察较短、候选未使用的非核心免费来源覆盖有限、当前持仓调整较大但未违反硬风控、个别市场状态样本偏少。候选实际使用的任何来源若未满足数据资格，仍是不可绕过的硬失败。人工确认必须保存结构化 warning code 和用户备注。

## 8. `/research` 信息架构

保留单一路由 `/research`，使用四个可深链接标签。桌面以开放面板、列表和比较矩阵为主，不将所有信息塞进重复卡片；移动端保持单列和固定优先级。

### 8.1 研究总览（默认）

首屏顺序：

1. 当前正式策略与最佳影子候选；
2. 当前 Agent Run；
3. 八项晋级闸门；
4. 最近候选与实验；
5. 人工启用或回滚状态。

现有大段研究目标输入从首屏移出。“新建 Agent 研究”打开独立 sheet，仍保留问题、最大轮数和是否读取 TradingAgents 报告。

### 8.2 因子库

桌面为注册表 + 详情双栏：名称/版本、来源、历史资格、Rank IC、冗余、状态；详情展示公式和 checksum、1/5/20/60 日指标、滚动 Rank IC、衰减、分位数单调性、中性化增量、数据可见性契约、Judge 结论和来源实验。

移动端注册表改为列表；详情在所选因子下方展开，不使用横向表格。

### 8.3 回测实验

页面顶部明确区分“自由探索”与“可晋级固定协议”。固定协议禁止修改 Judge、切分和最终留出集；用户与 Agent 只能改变允许研究的策略内容。

页面展示正式/候选在全区间、滚动样本外、最终留出集的对比；净值与 SPY、QQQ、等权和正式策略基准；开盘、VWAP、延迟、成本、点差、ADV、整股、现金和拒绝订单情景；实验身份与 checksum。

### 8.4 策略版本

页面展示版本时间线、候选与正式版本差异、硬风控未改变证明、最终启用检查、人工批准、生效时点、审计记录和回滚影响。

启用按钮只在全部硬门槛通过且 checksum 未过期时可用。旧信号、报告和回测不会因启用或回滚而变化。

## 9. API 设计

现有 API 保持兼容，新增严格 schema 端点：

- `GET /api/v1/research/overview`
- `GET /api/v1/research/factors`
- `GET /api/v1/research/factors/{factor_version_id}`
- `GET /api/v1/research/factors/{factor_version_id}/evaluations`
- `GET /api/v1/research/strategy-versions`
- `GET /api/v1/research/strategy-versions/{strategy_version_id}`
- `GET /api/v1/research/strategy-versions/{strategy_version_id}/diff`
- `POST /api/v1/research/strategy-versions/{strategy_version_id}/activation-requests`
- `POST /api/v1/research/strategy-activations/{activation_id}/rollback-requests`

现有 `POST /api/v1/backtests` 扩展可选 `strategy_version_id`；正式晋级回测不接受前端传入切分、Judge 或最终留出参数。所有耗时写操作返回 `202 RunAccepted`，页面通过现有安全 Run contract 轮询。

列表采用稳定 keyset cursor；所有响应严格解码，不允许原始模型 payload、密钥、任意 error dict 或非有限数字进入浏览器。

## 10. 启用、LIVE 刷新与回滚

### 10.1 启用

1. 用户查看候选与正式版本差异；
2. `PromotionService` 在事务内重新校验所有 checksum 和 gate；
3. 写入 `activation_requested` 与 pending activation；
4. 下一次 LIVE 刷新把数据文件写入不可变 staged snapshot，完成落盘、校验和及可读性验证，但不改变任何 active pointer；
5. 使用 staged snapshot 和待启用策略生成筛选、信号、今日决策和持仓影响；
6. 数据库作为 active pointer 的唯一真实来源；在同一数据库事务中保存 snapshot manifest、新决策、`strategy_version_id`、`activated` 事件，并同时切换 active data snapshot 与 `active_strategy`；
7. 提交成功即完成发布，不存在事务后的第二个可失败发布步骤；遗留文件指针若仍需兼容，只能由数据库 active pointer 派生且不得参与读取决策；
8. 任一步失败则数据库事务回滚，旧 snapshot、旧正式策略和旧今日决策保持有效；未被引用的 staged 文件可由后续清理任务回收，pending activation 保存安全失败原因并可重试。

### 10.2 回滚

回滚不把旧数据改回去，而是创建 `rollback_requested`，将目标设为上一正式版本。下一次成功 LIVE 刷新写入 `reactivated` 事件并更新 active pointer。被回滚版本和其历史决策继续可查。

### 10.3 冲突

双重启用、并发刷新或重复提交通过 active pointer 乐观锁、唯一 pending activation 和幂等 key 解决。若另一版本先激活，后请求返回 `activation_conflict`，必须重新加载差异，不自动覆盖。

## 11. 错误模型

固定安全错误类别：

| code | 含义与界面动作 |
|---|---|
| `insufficient_history` | 显示缺少的交易日、季度或新闻事件数 |
| `point_in_time_invalid` | 显示无法证明历史可见的字段 |
| `lookahead_detected` | 立即终止并阻断候选 |
| `provider_coverage_low` | 显示来源、日期和覆盖缺口 |
| `judge_gate_failed` | 显示失败 gate、实际值和阈值 |
| `backtest_execution_failed` | 显示成交价、流动性或拒绝订单原因 |
| `stale_evidence` | 要求重新验证，不允许启用 |
| `activation_conflict` | 重新加载正式版本和差异 |
| `live_refresh_failed` | 保留旧正式策略并允许安全重试 |
| `agent_failed` | 保存完成轮次和安全原因，正式策略不受影响 |

异常不能把候选标为成功，缺失指标不能显示成零。底层异常、原始 provider payload、模型响应和密钥不得写入公开错误字段。

## 12. 安全与隐私

- Agent 只读取冻结的研究上下文；是否读取已保存 TradingAgents 报告由用户显式控制；
- 投研上下文不包含 `.env`、API 密钥、券商凭据或原始持仓导入文件；
- 当前持仓只作为本地只读影响分析；
- 因子实现运行在受限工作目录和固定资源上限内；
- 不允许网络抓取由 Agent 自行发起，数据只能通过已注册 provider 和冻结快照进入；
- 激活不创建券商订单，不产生可被自动执行的订单队列；
- 所有 AI 输出必须先通过严格 schema、有限数值和代码 allowlist 验证。

## 13. 迁移与兼容

- 创建一条代表当前 `price-baseline-v2` 的基线正式策略版本；
- 现有 backtest、signal 和 factor study 不重写，不伪造 `strategy_version_id`；
- 新 backtest 与新 signal 强制绑定版本；
- 现有 `FactorStudyORM` 继续只读展示 legacy 记录；新 Judge 写入 `factor_evaluations`；
- 现有 `/research` 路由和 API 客户端逐步迁移，旧端点在一期内保持可用；
- 数据库迁移必须支持从当前真实 SQLite 升级，并在未知 schema 时安全失败；
- 迁移不会读取、修改或上传用户的 `.env`、持仓文件或运行时数据库副本。

## 14. 测试设计

### 14.1 领域与数据测试

- `observed_at > as_of` 必须失败；
- SEC 指标只能从 `filed_at` 后出现；
- 新闻来源失败不能变为中性值；
- 当前基本面不能回填历史；
- purge 和 embargo 精确排除边界样本；
- IC、ICIR、分位数、衰减、中性化和冗余对固定夹具产生确定结果；
- gate 实际值等于阈值时的包含关系必须明确测试；
- 非有限数字和 malformed schema 必须失败。

### 14.2 回测金标准

- 信号只使用当日及以前数据；
- 次日开盘、VWAP 和额外延迟对应正确会话；
- 15/30/50 bps、点差、滑点和冲击成本正确扣除；
- ADV 超限、缺少成交价、现金不足和整股约束产生结构化拒绝；
- 历史股票池按当日成员生效；
- SPY、QQQ、等权和正式策略基准时间对齐；
- 相同输入生成相同 checksum、成交和净值。

### 14.3 工作流与原子性

- Agent Run → 因子版本 → Judge → 策略版本 → 回测 → paper ready；
- 任一硬 gate 失败时无法创建激活请求；
- 合格候选批准后处于 pending，不立即改写今日决策；
- 下一次成功 LIVE 刷新原子切换策略并绑定新决策；
- 刷新任一步失败时 snapshot、active strategy 和 today decision 均保持旧值；
- 双重启用、重复请求、服务重启和快照变化不产生双激活；
- 回滚在下一次成功刷新生效，历史信号版本不变。

### 14.4 前端与浏览器

- 严格解码 overview、factor、backtest、version、activation 和 run 响应；
- 空值显示 `—` 或明确原因，不显示 `0`；
- 固定错误 code 显示对应中文说明；
- 研究总览、因子库、回测实验和策略版本可直接深链接；
- 1440px 桌面与 390px 手机无横向溢出；
- 移动因子列表和策略版本保持单列阅读顺序；
- 高风险启用/回滚具有独立确认和焦点管理；
- 浏览器 E2E 完整走通候选、失败 gate、成功批准、待生效、LIVE 生效和回滚。

## 15. 验收标准

功能完成必须同时证明：

1. 任一硬门槛失败时启用按钮不可用，API 也拒绝请求；
2. 价格、SEC 和新闻因子都能进入注册表，但无历史资格的数据不能晋级；
3. Agent 只能改变因子、权重、选股数和调仓频率；
4. 固定 Judge、最终留出集和硬风控不能通过 Agent、API 或前端改变；
5. 回测包含真实历史股票池、下一交易日执行、成本、延迟、容量、整股、现金和拒绝订单；
6. 合格候选只能由用户人工批准；
7. 批准只创建 pending activation；
8. 新策略只从下一次成功 LIVE 刷新开始影响今日决策；
9. 刷新失败时旧策略和旧决策继续可用；
10. 旧信号、报告、回测和版本永不改写；
11. 回滚可以恢复上一正式版本并保留完整审计；
12. 页面不显示模拟进度、虚构结果、演示数据或含糊通用错误；
13. 系统不连接券商，不创建或提交订单。

## 16. 视觉设计决策

已确认采用“四域研究工作台”：

- 研究总览；
- 因子库；
- 回测实验；
- 策略版本。

页面沿用 Northstar 现有浅色、克制、Apple 风格视觉系统。研究总览优先展示证据而不是输入表单；因子库使用注册表 + 详情；回测实验使用比较矩阵与情景证据；策略版本强调差异、人工决定和回滚。桌面保持专业密度，移动端不用横向表格，不复制桌面双栏。

可视化 brainstorming 文件保存在 gitignored 的 `.superpowers/brainstorm/62547-1786947652/`，仅作为本地设计过程证据，不作为生产资产。

## 17. 一期完成后的扩展边界

一期完成后才评估：

- Qlib 作为独立第二研究/回测校验器；
- 更完整的退市证券和历史指数成分数据；
- 新闻与 SEC 因子的长期历史补齐；
- 模拟组合的持续纸面观察；
- 私募场景下的权限、审批、模型风险和合规记录。

这些扩展必须使用当前定义的 factor version、strategy version、Judge policy 和 activation event 边界，不能绕过正式晋级流程。
