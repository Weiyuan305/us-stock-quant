# Northstar 首批十因子发现批次设计

- 日期：2026-09-03
- 状态：已确认
- 范围：公开研究候选、固定 Judge、双层留出、独立落盘、多因子组合、网页验收
- 产品边界：真实数据、个人研究、人工执行、禁止自动下单

## 1. 目标与结论

Northstar 将首批十个公开研究候选作为一个不可变实验家族登记，但把每个因子作为独立试验运行。一个因子的统计失败、数据阻断或系统故障不得抹掉其他九个因子的结果，也不得让整个批次被笼统显示为“成功”。

通过固定 Judge 的因子进入有效因子库；统计不合格、证据不足和执行故障分别进入可审计的失败状态。有效因子不会直接改变今日决策。系统按预先登记的去重与分组等权规则生成多因子挑战者，经过独立的策略外层留出、固定五情景回测、前向 shadow 和人工确认后，才成为每日决策使用的正式策略。

本轮只使用当前已经能够点时回放的数据。不会为了凑满十个结果填充演示数据，不会使用当前成分股倒推历史，不会在看见最终留出结果后修改公式、方向、窗口或权重。

## 2. 公开研究依据与实现边界

候选来自可复核的公开研究或公开指数方法，而不是社区帖子的历史收益截图：

- Jegadeesh 与 Titman 的中期动量后续样本检验：<https://www.nber.org/papers/w7159>
- Kenneth French 公开的动量、盈利能力、投资和估值组合：<https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_Library.html>
- AQR Quality Minus Junk 对盈利能力、增长、安全性与分红质量的公开定义：<https://www.aqr.com/Insights/Research/Working-Paper/Quality-Minus-Junk>
- Frazzini 与 Pedersen 的 Betting Against Beta：<https://www.aqr.com/Insights/Research/Journal-Article/Betting-Against-Beta>
- MSCI 多因子公开方法对动量、价值、质量和低波动的定义与前一日数据约束：<https://www.msci.com/eqb/methodology/meth_docs/MSCI_Diversified_Multiple_Factor_With_Low_Volatility_Indexes_Methodology_Aug2022.pdf>
- Harvey、Liu 与 Zhu 对因子动物园和多重检验的约束：<https://www.nber.org/papers/w20592>
- Bailey 与 López de Prado 的 Deflated Sharpe Ratio：<https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID2460551_code87814.pdf?abstractid=2460551>
- Bailey 等人的 Probability of Backtest Overfitting：<https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf>
- QuantConnect 关于点时数据、前视偏差、幸存者偏差和样本外验证的研究指南：<https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/research-guide>
- Microsoft Qlib 的 IC、Rank IC、回测与实验记录设计：<https://qlib.readthedocs.io/en/stable/component/recorder.html>

公开社区只用于发现候选和风险提示，不能单独成为晋级证据。论文结论也只构成先验假设；Northstar 自己的点时回测和固定 Judge 才决定候选是否进入本地有效因子库。

## 3. 冻结的十个候选

所有候选使用固定观察策略：`as_of=session_close`、`lag_sessions=1`、`missing=null`。除短期反转的主要预测期为 5 个交易日外，其余主要预测期为 20 个交易日。所有截面异常值在 1%/99% 分位缩尾后按当日截面 z-score 标准化。

| 顺序 | 名称 | 家族 | 因子表达式语义 | 预期方向 | 数据源 |
|---|---|---|---|---|---|
| 1 | 12-1 月动量 | momentum | `zscore(winsorize(momentum_12_1))` | 正向 | price_volume |
| 2 | 6-1 月动量 | momentum | `zscore(winsorize(momentum_6_1))` | 正向 | price_volume |
| 3 | 20 日短期反转 | reversal | `negate(zscore(winsorize(return(adjusted_close, 20))))` | 正向 | price_volume |
| 4 | 63 日低波动 | defensive | `negate(zscore(winsorize(volatility_63d)))` | 正向 | price_volume |
| 5 | 252 日低绝对 Beta | defensive | `zscore(winsorize(beta_252d_score))` | 正向 | price_volume, market |
| 6 | 波动调整 12-1 动量 | momentum | `zscore(winsorize(ratio(momentum_12_1, volatility_63d)))` | 正向 | price_volume |
| 7 | 盈利质量 | quality | `zscore(winsorize(sec_quality))` | 正向 | sec |
| 8 | 资产负债质量 | quality | `zscore(winsorize(sec_balance_quality))` | 正向 | sec |
| 9 | 盈利收益率 | value | `zscore(winsorize(sec_earnings_yield))` | 正向 | sec, price_volume |
| 10 | 自由现金流收益率 | value | `zscore(winsorize(sec_fcf_yield))` | 正向 | sec, price_volume |

`sec_quality` 沿用已实现的 ROE、净利率和自由现金流利润率组合；`sec_balance_quality` 是负债权益比取负；盈利收益率和自由现金流收益率使用当时可见的 SEC 数值与当日点时市值。SEC 修订只从修订真实可用时间起生效。

这些公式、方向和窗口在批次创建时形成规范 JSON 与 SHA-256 校验和。任何修改都必须创建新的模板版本与新批次，并在永久试验账本中增加试验次数。

## 4. 数据权威与三层时间分区

正式研究只使用 LIVE 权威快照和历史点时股票池。当前持仓可以在正式策略启用后接受评分，但不得因为今天持有某只股票就把它伪造成过去一直属于历史研究股票池。

价格因子批次至少需要 2076 个连续原始交易日，其中最早 252 日只用于构造 12-1 动量、252 日 Beta 等滞后特征，不进入绩效评价。完成预热后必须仍有 1764 个共同可评分交易日，并在两层留出之间保留 60 个不评分的结果隔离交易日：

1. 252 日特征预热区；
2. 1260 日用于开发和 purged walk-forward；
3. 随后 252 日是单因子最终留出区；
4. 60 日是单因子最长预测期的结果隔离区，单因子可以使用它形成已冻结留出信号的结果，但组合规则和策略回测不能把它当作评分样本；
5. 最后 252 日是多因子策略外层留出区。

权威目录封存完整三层历史，但 Agent 只收到独立生成的摘要 JSON，不能读取权威行情文件。`PointInTimePanelBuilder` 提供三种明确视图：`agent` 只看开发区，`factor_judge` 看开发区和单因子留出区，`strategy_backtest` 才能再读取策略外层留出区。单因子开发过程和 Agent 都看不到两个留出区。固定 Factor Judge 只在候选全部冻结且十次试验全部预登记后打开单因子留出区一次。组合规则也在此之前冻结。多因子组合只能在所有单因子终态落盘后机械生成，随后由 Strategy Backtest 打开外层留出区一次。

如果现有 LIVE 数据无法提供三层分区，候选或组合必须进入 `blocked`，并返回缺失的交易日、SEC 季度或覆盖率，不允许缩短留出、复用留出或改用演示快照。

固定 `factor-promotion-v1` 的其他门槛继续有效，包括 60 日 purge、20 日 embargo、80% 中位覆盖、70% 最低折覆盖、Rank IC、ICIR、方向命中率、五分位单调性、行业/规模中性结果、相关性与增量贡献。

## 5. 批次领域模型与审计

新增三个持久化边界：

### 5.1 `factor_discovery_batches`

保存不可变批次头：批次 ID、模板版本、LIVE 上下文快照、候选规范、候选规范校验和、数据/代码/Judge/依赖/环境校验和、预登记试验数、创建时间。批次头不保存可变的“当前成功”布尔值。

### 5.2 `factor_discovery_candidates`

每个批次固定十条，保存顺序、Factor Version ID、Factor Recipe 校验和、预留的 trial attempt ID，以及与批次头的一致性校验和。候选身份创建后不可更新或替换。

### 5.3 `factor_discovery_events`

追加式保存批次和候选状态变化：`registered`、`development_running`、`development_completed`、`judge_locked`、`qualified`、`rejected`、`blocked`、`failed`。事件含前序事件校验和，形成可验证链。API 从最新合法事件投影当前状态。

批次终态根据候选真实终态计算：全部到达统计或数据终态为 `completed`；存在仍可安全重试的系统故障为 `partial`；批次权威本身损坏才是 `failed`。批次完成不等于十个因子全部通过。

永久 Trial Ledger 在任何开发计算前一次性预留十个语义试验。相同 Factor Recipe 在同一数据/Judge 版本下重复提交不会获得新的“首次试验”身份；修改公式、窗口、方向、数据范围或评价规则都会产生新试验并计入 DSR/PBO。

## 6. 独立 Judge 与失败语义

每个候选独立调用现有 `FactorResearchService`、点时 Panel Builder、固定 `FactorJudge` 和不可变 Artifact Store。批次编排器不得复制指标实现或创建第二套 Judge。

终态语义：

- `qualified`：所有硬门禁通过，评估与证据制品完整；
- `rejected`：数据充分，但至少一个统计、成本、稳健性或增量门禁失败；
- `blocked`：历史长度、SEC 季度、点时股票池、覆盖率或权威来源不足；
- `failed`：网络、进程、数据库或制品写入等执行错误。

只有 `failed` 可以使用同一 candidate/trial/evaluation reservation 继续执行。`rejected` 和 `blocked` 不能通过普通重试生成另一组结果；数据权威发生实质变化时必须创建新上下文与新批次。

每个因子至少展示并保存：1/5/20/60 日 IC 和 Rank IC、主要周期 ICIR、方向命中率、五分位收益与折稳定性、行业/规模中性 Rank IC、与现有因子最大秩相关、消融夏普增量、净成本收益、夏普、最大回撤、换手、盈亏平衡成本倍数、DSR 概率、PBO、各市场阶段与参数邻域结果。

成本门槛沿用固定 Judge：15 bps 基础成本、30 bps 正信息比率检查、50 bps 压力成本，并保留一交易日延迟压力。

## 7. 组合策略规则

组合规则在单因子最终留出打开前固定为 `factor-family-equal-v1`：

1. 只接收 `qualified` 因子；
2. 按 momentum、reversal、defensive、quality、value 分组；
3. 只使用开发和 walk-forward OOS 因子收益计算秩相关；
4. 同组相关性高于 0.85 时，保留开发期稳健性下界更高者；若完全相同，按冻结顺序优先，不能查看留出收益；
5. 合格家族等权，家族内保留因子等权；
6. 不做基于收益最大化的权重搜索；
7. 固定双周调仓、目标持仓数沿用当前正式策略，不改变 `northstar-hard-risk-v1`；
8. 少于三个不同家族通过时，不生成可晋级的多因子挑战者。

生成的 Strategy Version 继续由 `StrategyCompiler` 规范化并关联全部 Factor Version 与 Evaluation。Strategy Backtest 使用现有交易、滑点、公司行动、现金和基准引擎，但读取独立的策略外层留出分区。

挑战者必须在净成本夏普、净收益、最大回撤、折胜率、压力成本、延迟执行和容量检查上通过固定晋级门禁，并同时展示相对当前正式策略、SPY 和同期点时股票池等权组合的结果。

即使外层回测通过，也只进入 `strategy_candidate`，随后进入前向 `shadow`。只有 shadow 证据完整且用户人工确认激活后，新的 Strategy Version 才进入 `active`。系统永不自动向券商发送订单。

## 8. API 与网页

新增 API：

- `POST /api/v1/research/factor-discovery-batches`：只接受 `template_id=northstar-public-evidence-ten-v1` 与幂等键；创建并运行预登记批次；
- `GET /api/v1/research/factor-discovery-batches`：分页列出批次真实汇总；
- `GET /api/v1/research/factor-discovery-batches/{batch_id}`：返回十个候选、状态、失败码、版本和证据链接；
- `POST /api/v1/research/factor-discovery-batches/{batch_id}/resume`：仅继续 `failed` 的既有预留执行，不创建新试验；
- 现有因子详情、评估和证据 API 继续作为单因子权威来源。

研究页新增“因子发现批次”入口与以下视图：

- 批次总览：真实显示 `通过 N / 拒绝 N / 阻断 N / 执行失败 N`；
- 有效因子库：只显示具备 `qualified` Judge 证据的版本；
- 失败因子库：保留 rejected、blocked、failed，显示首次硬失败和可重试性；
- 组合策略：显示入选/剔除原因、家族权重、相关性、消融贡献和三基准曲线；
- 单因子详情：显示公式、方向、来源、数据覆盖、分区、指标、门禁、成本压力和证据校验和。

页面不把“批次完成”写成“全部有效”，不把 `blocked` 写成“暂时待定”，不把参考基线称为正式策略。统计失败不能显示普通重试按钮。所有股票详情、筛选和今日决策继续读取同一个 Active Strategy Resolver，避免结论冲突。

## 9. 执行顺序与恢复

批次按冻结顺序串行运行 Judge，降低本机内存峰值，并使审计日志确定。每完成一个候选立即写事件和制品；程序退出后从第一个非终态候选恢复。

恢复时必须验证批次头、候选清单、上下文、试验预留、Judge 版本和前序事件链。任何身份不一致都让批次进入不可重试的权威故障，不能“从头再跑”覆盖历史。

首批十因子是固定模板，不调用生成模型修改公式。未来用户自然语言因子仍由 Agent 转换为受限 Factor Contract DSL；Agent 无权访问最终留出、改 Judge、执行任意 Python、联网、改变风控或激活策略。

## 10. 验收标准

### 自动化

- 模板严格生成上述十个唯一、规范化 Factor Recipe；
- 创建批次前一次性预留十次语义试验，失败恢复不增加计数；
- 任意一个候选 rejected/blocked/failed 不影响其他候选落盘；
- 两个留出区在开发和 Agent DTO 中不可见，且不存在重叠；
- 使用当前成分股替代历史股票池、SEC 期末日期替代 available_at、缺失值填充或提前使用修订数据时测试必须失败；
- 组合规则只读取 qualified 因子和开发/OOS 相关性，不读取单因子留出收益排序；
- 少于三个家族时不生成晋级候选；
- Strategy Backtest 只能读取策略外层留出一次；
- `failed` 恢复幂等，`rejected/blocked` 普通重试被拒绝；
- API 严格校验枚举、校验和、分页和安全错误文案；
- 数据库迁移升级与降级测试通过；
- 后端完整测试、前端测试、类型检查、生产构建和 secret scan 通过。

### 真实网页验收

- 使用真实 LIVE 数据创建首批十因子批次；
- 页面持续显示每个候选的真实进度，刷新后状态不丢失；
- 打开每个终态因子的详情并核对曲线、分区、指标、门禁和制品；
- 人为制造一个可恢复执行失败，恢复后试验次数不变；
- 确认失败因子不会进入组合，相关因子按预登记规则剔除；
- 确认组合策略未通过或未人工激活前，今日决策的 Active Strategy ID 不变化；
- 若真实历史覆盖不足，页面必须明确显示缺口，本轮验收结论为 blocked，而不是伪造通过结果。

## 11. 非目标

- 不新增或轮询第三方账号以绕过免费额度或服务条款；
- 不抓取无法证明历史可用时间的数据；
- 不根据十次结果手调窗口、方向、权重或 Judge 门槛；
- 不自动激活策略、不自动下单；
- 不在本轮构建 macOS 安装包；
- 不承诺任何因子一定跑赢 SPY，也不把历史通过等同于未来盈利保证。
