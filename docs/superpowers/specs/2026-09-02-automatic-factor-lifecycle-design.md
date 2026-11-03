# Northstar 自动因子发现、验证、晋级与决策闭环设计

- 日期：2026-09-02
- 状态：设计章节已逐项确认，等待用户书面规格复核
- 适用项目：`us-stock-quant`
- 产品边界：真实数据、个人研究、人工执行、禁止自动下单

## 1. 结论

Northstar 将形成一条不可绕过的自动因子生命周期：用户用自然语言提出投资假设，Agent 将假设编译成受限的 `Factor Contract`，确定性引擎完成点时数据构建、因子分析、固定 Judge、历史回测、组合增量验证和未来影子观察。统计无效的候选进入失败因子库；通过因子层验证的候选进入合格因子库，但只有完成冗余、消融、组合回测、影子观察并由用户人工批准的策略版本，才允许进入正式今日决策。

“成本后样本外收益超过大盘”是晋级的必要证据之一，不是唯一标准。因子还必须通过经济逻辑、数据资格、时间隔离、多重试验、稳健性、容量、成本、冗余和组合增量门槛。系统不得为了得到正结论而反复调整候选、切分或 Judge。

最终职责边界为：

```text
Agent：提出并结构化可检验假设
确定性因子引擎：计算因子值和分析证据
固定 Judge：决定统计证据是否合格
组合引擎：决定候选是否带来成本后增量
影子运行：收集真正未来证据并监控衰减
用户：批准或拒绝正式策略版本
风险引擎：生成确定性金额、股数、风险出口和失效条件
用户：在券商手工执行
```

Agent、第三方库和前端均无权提交订单、修改冻结留出集、修改固定 Judge、突破风险上限或自行激活策略。

## 2. 与既有规格的关系

本设计是以下规格的增量收敛，不重写已完成的账户、数据权威和统一决策能力：

- `2026-08-17-factor-research-promotion-design.md`；
- `2026-08-27-manual-actionable-factor-product-design.md`；
- `2026-08-26-personal-quant-account-loop-design.md`；
- `2026-08-21-unified-company-decision-design.md`；
- `2026-08-13-strategy-validation-design.md`。

发生冲突时，本设计只在以下范围内优先：

1. 影子观察最低期限为硬门槛，不允许人工缩短；
2. 合格因子不能直接加入今日决策，必须先形成 challenger 并完成人工激活；
3. 试验次数按语义因子族累计，而不是只按公式 checksum；
4. 因子生命周期采用本设计中的完整状态模型；
5. 新增以当日开盘账户权益为基准的 5% 日内风险熔断。既有 IPS 的 15% 最大组合回撤仍然存在，两者是不同约束。

### 2.1 当前实现缺口

当前代码已经能够在固定研究流程结束后保存因子最终评估、锁定合格因子并编译候选策略，也已经存在可独立提交的版本化回测服务和回测证据读取页面；但是“因子合格”尚未自动触发固定组合回测。因此现状是两段能力分别存在，并不是完整闭环。

本设计最先要消除的关键断点是：

```text
qualified factor
  -> immutable strategy candidate
  -> idempotent fixed-backtest submission
  -> five scenarios and dual benchmarks
  -> persisted evidence
  -> factor/strategy detail visibility
```

在数据库、后台任务和页面三处同时出现同一组可追溯证据之前，不得宣称自动回测链路完成。

## 3. 成功标准与非目标

### 3.1 成功标准

一次真实闭环必须能够从任一因子或今日决策反向追溯到：

```text
用户原始假设与授权
  -> 预登记 Factor Contract
  -> 语义因子族与完整试验账本
  -> Point-in-Time 数据清单
  -> 因子计算与固定 Judge
  -> 因子层回测与失败/合格结论
  -> 相对当前正式策略的 challenger
  -> 冗余、消融与五情景组合回测
  -> 真实未来影子观察
  -> 用户人工激活事件
  -> 正式策略版本
  -> 账户、持仓、现金和风险快照
  -> 唯一今日动作、金额、股数和风险出口
```

应用关闭、电脑休眠、网络中断或模型调用失败后，任务必须从最后一个完整检查点恢复，不得丢失试验记录或重新消费冻结留出集。

### 3.2 非目标

- 自动连接券商、提交订单、撤单或出金；
- 高频、分钟级、tick 级或延迟套利；
- 让大模型直接预测价格并输出不受约束的交易动作；
- 在正式运行时执行 Agent 生成的任意 Python；
- 用 Demo、虚构中性值、当前基本面回填或静默降级填补缺失证据；
- 仅凭单次历史收益、单个 Sharpe 或单一市场区间认定因子有效；
- 为了让 CI 或产品验收通过而调优某个候选因子。

## 4. 完整生命周期

### 4.1 主链路

```mermaid
flowchart TD
    A["用户自然语言假设"] --> B["Agent 生成 Factor Contract"]
    B --> C["语义去重与试验预登记"]
    C --> D["Point-in-Time 数据资格"]
    D --> E["受限 DSL 编译与因子计算"]
    E --> F["固定 Factor Judge"]
    F -->|拒绝/证据不足| G["失败或不确定因子库"]
    F -->|因子层合格| H["qualified_not_active"]
    H --> I["自动构建 challenger"]
    I --> J["相关性、消融、五情景组合回测"]
    J -->|无成本后增量| G
    J -->|组合层合格| K["真实未来影子观察"]
    K -->|衰减/数据异常| L["degraded / suspended"]
    K -->|满足硬期限| M["用户人工审批"]
    M -->|批准| N["active strategy version"]
    M -->|拒绝| O["保留证据，不激活"]
    N --> P["统一今日决策与人工执行建议"]
```

失败因子库、合格因子库和活跃因子库是同一追加式账本的不同查询视图，不是彼此复制的三套数据。

### 4.2 生命周期状态

- `rejected`：经济逻辑、数据、统计、成本、稳健性或组合增量存在硬失败；
- `inconclusive`：证据不足，既不能宣称有效，也不能宣称无效；
- `qualified_not_active`：通过因子层门槛，但尚未完成组合层或影子层验证；
- `strategy_candidate`：已形成 challenger 并通过组合层固定协议；
- `shadow`：正在收集预登记的真实未来证据；
- `active`：用户已批准且当前正式策略引用该因子版本；
- `degraded`：激活后指标恶化，停止增配并进入观察；
- `suspended`：数据、计算或硬风险异常，停止参与新的正式买入建议；
- `retired`：失效或被替代，不再参与正式策略，但历史证据永久保留。

状态变化只追加事件，不覆盖旧状态和旧报告。

## 5. Factor Contract 与 Agent 安全边界

### 5.1 预登记内容

任何回测开始前，候选必须冻结以下合同：

- 名称、语义因子族、父版本和经济逻辑；
- 原始假设来源及其证据类型；
- 规范化公式、方向、预测周期和预计持仓周期；
- 适用股票池、行业和市场状态；
- 输入字段、来源、发布时间、可用时间和发布延迟；
- 缺失值、异常值、去极值、中性化和标准化规则；
- 调仓频率、预期换手、容量、成本和失效条件；
- 主要指标、固定阈值、数据切分和停止条件；
- 语义指纹、DSL checksum、数据需求 checksum 和创建者。

看到任何开发集、walk-forward 或留出结果后的改动都必须创建新 `FactorVersion` 和新 `Trial`，并计入同一语义因子族的试验总数。

### 5.2 受限 DSL

Agent 只能引用注册字段和受限运算符，包括滞后、滚动窗口、横截面排序、标准化、去极值、中性化及固定组合。它不能：

- 执行任意 Python、Shell 或动态导入；
- 直接联网或读取钥匙串、`.env`、完整账户和人工成交；
- 读取冻结最终留出集；
- 修改 Judge、风险规则、股票池、成本、切分或组合激活状态；
- 在缺失数据时发明替代值；
- 直接生成正式买卖结论。

当前 DSL 无法表达的研究假设进入 `operator_extension_review`，由确定性代码、静态检查、测试和人工审核新增运算符后才能重新预登记。

### 5.3 研究轮次

默认最多 15 轮，用户可以增加。满足任一条件时提前停止：

- 候选通过当前阶段全部固定门槛；
- 连续预登记轮次没有独立增量；
- 达到用户预算或模型费用上限；
- 数据资格、经济逻辑或 DSL 能力形成不可恢复阻断；
- 用户取消任务。

模型调用前必须显示将发送的数据类别、股票代码、分析日期、模型和费用授权。取消、超时和失败均保存为试验事件。

## 6. 数据与时间语义

### 6.1 点时字段

每项输入必须记录：

- `event_time`：事件实际发生时间；
- `published_at`：外部公开发布时间；
- `available_at`：Northstar 当时可安全使用的时间；
- `as_of`：本次计算的知识截点；
- `received_at`：本机实际接收时间；
- 来源、授权、字段版本和 checksum。

回测只能读取 `available_at <= as_of` 的信息。SEC 修订、历史成分股、退市、并购、代码变更、拆股、分红、停牌和不可交易状态必须使用当时版本。

### 6.2 缺失值

“来源健康且确认没有事件”可以按 Factor Contract 记为明确中性；“来源失败、限流、未授权、数据过期或覆盖未知”必须保持缺失。正式策略不得对缺失因子静默重新分配权重。

当有效覆盖低于策略版本的固定阈值时：

- 该股票只能进入 `DATA_BLOCKED` 或人工复核；
- 不输出伪精确股数和金额；
- 其他证据完整的股票继续运行；
- 页面展示缺失来源、影响范围、最后有效时间和恢复方法。

## 7. 三层固定验证

### 7.1 因子层

使用 Qlib 能力和 Northstar 固定 Judge 计算：

- IC、Rank IC、ICIR、方向命中率；
- 分位数组合收益、单调性、衰减和换手；
- 行业、市值和 Beta 中性化后的增量；
- 数据覆盖、异常、剔除、填充和不可交易样本影响；
- 参数邻域、窗口、方向和预测周期稳定性；
- purged walk-forward、embargo 和冻结最终 holdout；
- Deflated Sharpe、PBO、时间序列 block bootstrap 和完整试验次数；
- 15、30、50 bps 及流动性冲击后的成本敏感性；
- 不同市场状态、行业和规模区间的稳健性。

任何未来泄漏、当前成分回填、最终留出复用或时间字段不完整均为不可人工绕过的硬失败。

### 7.2 策略层

因子层合格后，系统自动以当前 `active strategy` 为父版本构建 challenger。候选必须完成：

- 与活跃因子的相关性和语义冗余检查；
- 移除/加入该因子的消融实验；
- 成本后样本外收益和风险增量；
- 因子选择、行业、Beta、市值、现金和成本归因；
- SPY 与同期可投资股票池等权双基准；
- 基础、成本压力、额外延迟、容量压力和不利市场状态五类情景；
- 当前正式策略与 challenger 的持仓、换手、回撤和现金差异；
- 交易日历、成交、费用、持仓和净值的独立数值核验。

合格因子不会被全部机械叠加。challenger 必须证明自己相对当前策略具有简洁、正交、可执行且成本后稳定的增量，否则保留因子层证据但不进入策略候选。

### 7.3 真实未来影子层

影子观察只使用因子锁定后实际到来的数据。最低期限为硬门槛：

- 周频：至少 52 次观测且覆盖 252 个交易日；
- 双周频：至少 30 次观测且覆盖 300 个交易日；
- 月频：至少 20 次观测且覆盖 420 个交易日。

用户可以延长，不能缩短。观察期监控 IC、成本后超额收益、换手、容量、拥挤、数据覆盖、执行偏差和相对正式策略的增量。短期表现优秀不能提前激活；真实未来证据恶化则进入 `degraded` 或 `suspended`。

## 8. 因子库与单因子页面

### 8.1 因子库视图

因子库提供以下稳定视图：

- 正式活跃；
- 合格待验证；
- 验证中；
- 证据不足；
- 已失败/已退休。

列表展示因子族、版本、来源、状态、主周期 Rank IC、样本外成本后收益、DSR/PBO、与活跃策略相关性、影子进度和最近更新时间。失败因子不能删除或隐藏试验次数。

### 8.2 单因子详情

每个因子使用同一结构，无论成功或失败：

1. 顶部明确结论、生命周期状态和第一个硬失败原因；
2. 毛收益、净收益、SPY、同期可投资股票池等权净值对比；
3. 开发、walk-forward、最终 holdout 和影子区间边界；
4. 年化收益、超额收益、Sharpe、Sortino、最大回撤、Calmar、信息比率、换手和成本；
5. IC、Rank IC、ICIR、分位数组合、衰减、中性化和覆盖；
6. DSR、PBO、语义因子族试验次数、参数敏感性和 block bootstrap 区间；
7. 牛市、熊市、高低波动、行业和规模状态结果；
8. 与活跃因子的相关性、消融增量和 challenger 组合贡献；
9. Factor Contract、数据清单、代码/DSL checksum、依赖版本和完整运行谱系。

页面不得只显示一个回测收益或将历史结果表述为未来保证。

## 9. 正式策略与每日决策

### 9.1 激活规则

只有满足以下条件的 `StrategyVersion` 才能由用户批准：

- 所引用的因子版本仍与通过验证时的 checksum 一致；
- 因子层、策略层和影子层全部完成；
- 数据、Judge、成本、风险和依赖环境仍有效；
- 没有未解决的硬失败或衰减事件；
- 用户看到 challenger 与当前正式策略的完整差异并人工批准。

批准只影响下一次成功生成的正式 Decision Snapshot，不改写历史回测、历史报告或历史建议。

### 9.2 多因子合成

每日决策只读取当前正式策略引用的因子版本。所有因子使用同一权威数据快照，按预登记方式去极值、标准化、中性化并使用固定版本权重合成。流程固定为：

```text
同一 Point-in-Time 快照
  -> 活跃因子值与覆盖检查
  -> 固定标准化、中性化和权重
  -> 组合目标权重
  -> 当前账户和持仓差异
  -> No-trade Band、成本、流动性和硬风控
  -> 唯一正式动作与人工执行建议
```

今日决策、公司详情、新闻和 AI 投研必须引用同一 `DecisionSnapshot`。界面可展示支持和反对该结论的因子贡献，以及新闻/AI 与量化结论的分歧，但只能有一个正式动作：`BUY`、`ADD`、`HOLD`、`REDUCE`、`SELL` 或 `DATA_BLOCKED`。

### 9.3 股数、金额与风险出口

“单笔风险 2%”定义为计划最大亏损不超过生成决策时账户权益的 2%，不是仓位占比 2%：

```text
risk_budget = account_equity * 2%
shares_by_risk = floor(risk_budget / abs(entry_price - risk_exit_price))
```

最终股数还必须同时受现金、单股集中度、行业集中度、流动性、整数股和 Kelly 上限约束。没有可信风险出口时只能展示研究结论或人工复核，不能输出精确股数。

Kelly 只在组合层采用四分之一 Kelly，并且只允许缩小仓位。估计必须使用冻结 holdout 与真实影子观测；样本不足时 Kelly 不可用。它永远不能突破 2% 单笔风险、现金、集中度和流动性限制。

### 9.4 两类回撤约束

- 既有 IPS 最大组合回撤默认 15%，用户可以调低或按既有规则配置；
- 新增日内风险熔断以当日开盘账户权益为基准，最大为 5%，用户可以调低但不能调高。

触发 5% 日内熔断时，确定性风险引擎进入 `risk_halt`：停止新的买入和增仓建议，生成减仓、退出或复核建议。Agent 无权解除。下一交易日必须重新核验账户、行情和数据健康，并由用户明确解除；系统不得静默恢复，更不得自动提交平仓订单。

## 10. 成熟开源组件复用

### 10.1 正式候选

- **Microsoft Qlib**：Point-in-Time 面板适配后的因子分析、IC/Rank IC/ICIR、分层收益、衰减和实验记录；
- **Microsoft RD-Agent**：复用研究假设、反馈循环和固定评估协议思想，以及满足采用门槛的独立模块；不嵌入其任意代码执行或完整 Linux 优先运行时；
- **skfolio**：组合优化、交叉验证和风险估计的主候选；
- **QuantStats**：通用绩效指标与报告的主候选；
- **exchange_calendars**：XNYS 交易日历；
- **PyPortfolioOpt / Riskfolio-Lib**：可选 CI 或离线数值 oracle，不同时打包为正式运行时。

### 10.2 明确不采用

- 原 Quantopian Alphalens 已归档，Qlib 已覆盖本项目需要的核心分析；
- vectorbt 不进入正式运行时：其许可证和大规模参数搜索模式不符合当前分发与防过拟合边界；
- LEAN、Backtrader、Qlib 或 RD-Agent 均不替代 Northstar 的账户、风险、激活、审计和无订单边界。

### 10.3 第三方采用门槛

任何依赖必须依次通过：

```text
许可证允许当前分发方式
  -> Python 3.12
  -> macOS Apple Silicon
  -> 确定性离线运行
  -> 固定版本和哈希
  -> 与 Northstar 固定样本数值对账
  -> DMG 体积、启动和性能验收
```

升级第三方库必须创建新的计算环境版本。旧实验继续绑定旧环境，不允许用新依赖静默重写。

## 11. 落盘、版本与审计

### 11.1 存储边界

- SQLite 保存研究任务、因子合同、试验、评估、策略、审批、状态事件和今日决策；
- Parquet/Arrow 保存因子值、行情切片、持仓、交易、净值和大规模时序工件；
- 内容寻址文件存储按 SHA-256 保存图表、报告、模型输出和数据清单；
- macOS 钥匙串只保存数据源和模型密钥；数据库只保存非敏感配置状态。

### 11.2 核心不可变实体

- `research_runs`：用户假设、授权、模型、预算、轮数、状态；
- `factor_families`：语义身份和跨版本试验总数；
- `factor_versions`：冻结的 Factor Contract、DSL 和 checksum；
- `factor_trials`：每次参数、切分、种子、成本、环境和结果；
- `factor_evaluations`：因子、策略、影子三层固定证据；
- `strategy_versions` / `strategy_version_factors`：固定因子集合、权重和规则；
- `strategy_events`：创建、验证、影子、批准、暂停、退休和回滚；
- `activation_decisions`：用户批准、拒绝及证据 checksum；
- `decision_snapshots`：每日唯一正式结论及完整证据绑定；
- `research_artifact_manifests`：Parquet、图表和报告路径、哈希和保留规则。

修改公式、数据、费用、风险、权重或依赖环境均产生新版本。旧记录不能覆盖，数据修订只能创建新评估。

## 12. 运行、恢复与错误语义

### 12.1 自动运行边界

用户启动并确认模型费用后，系统自动完成 Factor Contract、试验登记、数据冻结、因子计算、Judge、因子层回测、因子库落盘、challenger 和组合回测。进入影子观察后由本机调度器按预登记频率继续收集证据。系统可以自动准备“待批准”候选，但不能自动激活。

每个阶段保存输入 checksum、幂等键、心跳和检查点。相同输入、数据、代码、环境和配置只产生一个逻辑结果。应用关闭、睡眠、网络异常或进程崩溃后，从最后一个完整检查点继续。

### 12.2 错误分类

- `credential_invalid`：凭证错误或权限不足；
- `provider_rate_limited`：来源限流，可按固定退避恢复；
- `provider_unavailable`：网络或服务不可用；
- `data_stale`：证据过期；
- `coverage_insufficient`：样本覆盖不足；
- `model_output_invalid`：模型未遵守 Factor Contract schema；
- `dsl_unsupported`：受限 DSL 无法表达；
- `statistically_rejected`：统计证据无效；
- `overfit_rejected`：DSR、PBO、参数或 bootstrap 门槛失败；
- `cost_rejected`：加入真实成本后失效；
- `redundant_rejected`：与现有因子重复且无组合增量；
- `risk_blocked`：研究证据存在，但账户硬风险阻止正式动作。

网络、限流和进程异常可重试；统计失败、过拟合、成本失败、冗余和数据资格失败不能通过重复运行刷成成功。

### 12.3 真实进度

界面显示当前阶段、已完成阶段、当前因子、数据范围、最近心跳、已用轮数、模型调用和估算费用。等待限流、网络、影子期限或人工批准必须使用不同状态。超过固定时间无心跳时进入 `stalled`，用户可从检查点恢复，不能长期停在一个虚假的百分比。

## 13. 测试与真实验收

CI 不要求某个候选必须跑赢大盘。强迫 CI 得到正收益会诱导调参和过拟合。CI 验证的是计算、隔离、状态、证据和产品行为正确；某个真实候选可以诚实地得到 `qualified_not_active`、`rejected` 或 `inconclusive`。

### 13.1 数学与时间语义

- Qlib、QuantStats、skfolio 与 Northstar 在固定小样本上的数值对账；
- 手算 fixture 验证收益、复权、费用、换手、IC、Sharpe、回撤、风险股数和 Kelly 上限；
- 未来值、当前成分回填、错误 SEC 可见时间和错误公司行为必须触发失败；
- 覆盖拆股、分红、退市、并购、停牌、缺失成交和不可交易状态；
- 相同输入和环境产生相同 checksum、持仓、净值和结论。

### 13.2 正负控制

- 使用经典动量、质量和低波动作为流水线正控制，但不要求它们在当前样本必然晋级；
- 使用随机因子、未来收益泄漏、参数单点尖峰和极高换手作为负控制；
- 负控制必须被对应的泄漏、稳健性、过拟合或成本 gate 阻断；
- 看到结果后改名或微调公式仍必须计入原语义因子族的试验次数。

### 13.3 端到端

真实验收必须跑通：

```text
自然语言假设
  -> Factor Contract
  -> 受限 DSL
  -> 固定 Judge
  -> 因子层回测
  -> 因子库落盘
  -> challenger
  -> 五情景组合回测
  -> 影子状态
```

断言至少包括：

- 因子合格后自动提交固定组合回测，而不是停在“已编译”；
- 五情景、双基准、失败原因和试验谱系均已落盘并可在页面读取；
- 拒绝候选进入失败因子库且不能删除；
- 重复请求幂等，崩溃、休眠和限流后可恢复；
- 新候选不会改变当前 active strategy；
- 今日决策只引用正式激活的因子和同一 Decision Snapshot；
- 任何路径都不存在 Demo 或静默伪造回退。

### 13.4 CI 分层

- **Pull Request CI**：完全离线的单元、属性、迁移、API、前端、数值 fixture、防泄漏和端到端 contract 测试；
- **Nightly Real Providers**：使用 Actions Secrets 验证真实来源、最新交易日、覆盖、双源差异和限流语义；
- **Release CI**：在 macOS arm64 构建、启动、迁移、Keychain、调度、DMG 安装和无订单边界验收；
- **Manual Real Campaign**：经用户授权产生模型费用，运行真实因子发现和完整固定回测，并保存可审计工件。

Nightly 外部来源失败必须区分产品缺陷、凭证问题、限流和供应商中断；不能把外部限流伪装为代码通过，也不能让来源波动随机阻断离线 PR CI。

### 13.5 完成定义

只有同时满足以下条件，才允许宣称本功能完成：

1. Pull Request CI、本机 CI 等价流程和 `git diff --check` 全部通过；
2. 真实来源验收记录了来源、时间、条数、最新交易日、覆盖和错误语义；
3. 一个真实研究假设和一个负控制完整走过流水线并持久化真实结论；
4. 自动 `qualified -> challenger -> fixed backtest` 链路具有数据库和页面证据；
5. 因子详情页可读取双基准、分区、稳健性、试验和谱系工件；
6. 正式策略未被候选或失败任务意外修改；
7. 今日决策只读取 active strategy、真实账户和固定风险规则；
8. 全新数据库、既有数据库迁移、应用重启、睡眠、断网和限流恢复通过；
9. Apple Silicon DMG 的安装、启动、设置、调度和真实 Core 验收通过；
10. 不存在 Demo 数据、虚构中性值、静默降级、冲突结论或券商订单接口。

## 14. 实施边界与顺序

本设计属于一个产品闭环，但实施必须拆成可独立验收的工作包：

1. Factor Contract、语义因子族和追加式试验账本；
2. 受限 DSL、Agent schema 和安全执行边界；
3. Qlib 因子分析适配与固定工件；
4. 固定 Judge、DSR/PBO/bootstrap 和失败因子库；
5. 自动 `qualified -> challenger -> backtest` 编排与五情景组合证据；
6. 因子库、单因子详情和试验谱系界面；
7. 影子调度、衰减、暂停和人工激活；
8. active-only 多因子决策、风险股数、Kelly 和日内熔断；
9. 第三方库数值对账、恢复、真实来源和 Apple Silicon 发布验收。

依赖顺序为 `1 -> 2/3 -> 4 -> 5/6 -> 7 -> 8 -> 9`。每个工作包使用独立迁移、TDD、回归和真实验收；不能用一个大提交同时修改全部模块。

## 15. 研究依据

本设计参考以下公开研究和工程实践，并将其作为方法来源而非收益承诺：

- Arnott、Harvey、Markowitz，[A Backtesting Protocol in the Era of Machine Learning](https://people.duke.edu/~charvey/Research/Published_Papers/P138_A_backtesting_protocol.pdf)：预登记、完整试验记录、样本外污染和成本；
- Bailey 与 López de Prado，[The Deflated Sharpe Ratio](https://doi.org/10.2139/ssrn.2460551)：多重试验后的 Sharpe 校正；
- Bailey 等，[The Probability of Backtest Overfitting](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253)：回测过拟合概率；
- Feng、Giglio、Xiu，[Taming the Factor Zoo](https://www.nber.org/system/files/working_papers/w25481/w25481.pdf)：新因子的冗余和增量检验；
- McLean 与 Pontiff，[Does Academic Research Destroy Stock Return Predictability?](https://onlinelibrary.wiley.com/doi/10.1111/jofi.12365)：样本外和发表后的因子衰减；
- Patton 与 Weller，[What You See Is Not What You Get](https://public.econ.duke.edu/~ap172/Patton_Weller_2020_JFE.pdf)：实现成本和可交易收益；
- [Microsoft Qlib](https://github.com/microsoft/qlib) 与 [RD-Agent](https://github.com/microsoft/RD-Agent)：可复现因子研究、实验记录和受约束研究反馈；
- [AQR Fact, Fiction and Factor Investing](https://www.aqr.com/Insights/Research/Journal-Article/Fact-Fiction-and-Factor-Investing) 与 [Tactical Tilts and Foregone Diversification](https://www.aqr.com/Insights/Research/White-Papers/Tactical-Tilts-and-Foregone-Diversification)：因子证据、分散和策略倾斜；
- [Two Sigma Factor Lens](https://www.twosigma.com/articles/introducing-the-two-sigma-factor-lens/)：简洁、正交和可执行的因子集合；
- [Federal Reserve SR 11-7 Model Risk Management](https://www.federalreserve.gov/frrs/guidance/supervisory-guidance-on-model-risk-management.htm)：模型验证、治理和持续监控。
