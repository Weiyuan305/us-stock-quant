# 个人量化账户闭环设计

状态：已完成方案讨论，等待书面规格复核

日期：2026-08-26

## 1. 背景与结论

Northstar 已具备真实数据快照、固定 60 只研究池、持仓覆盖层、因子研究、固定 Judge、不可变回测、新闻与 AI 证据、统一公司决策和本机常驻运行。下一阶段不再增加平行结论或更多展示模块，而是建立个人账户的事实闭环：

1. 只有满足正式数据、策略和账户约束的结果才能给出可执行股数；
2. 真实交易、现金、费用、税费和股息形成不可变账户账本；
3. 系统建议与用户实际成交可以逐笔核对，并形成真实绩效和执行偏差；
4. 固定等权策略继续作为正式基准，执行层先解决整股、现金和最小交易约束；
5. 风险预算仓位只能作为研究 Challenger，通过既有晋级门槛后才能替代等权基准。

当前在线验收暴露了四个直接问题：

- operations 仍可能为 `partial`，SIP 与公司行动证据不完整；
- LIVE 截面可能只有动量和风险，质量与估值为空；
- 当前目标组合固定为 20 只、每只 5%，小账户会产生不足 1 股的建议；
- 组合只保存当前持仓和现金快照，不能重建真实现金流、绩效和建议执行结果。

因此本设计分成三个有依赖顺序的子项目。每个子项目独立迁移、独立测试、独立验收；前一阶段未通过，不启用后一阶段的正式写入口。

## 2. 范围

### 2.1 子项目 A：正式结论真实性门禁

- 收敛 LIVE 数据、策略、账户和执行约束的统一 readiness；
- 修复新闻流异常影响应用停止与重启的问题；
- 缺失正式因子、权威证据或策略门槛时，保留研究展示但阻止精确股数；
- 前端在今日总览和公司详情顶部显示同一个 readiness，不在不同页面推导状态。

### 2.2 子项目 B：真实账户交易账本

- 增加一个默认个人投资账户；数据模型允许未来扩展多账户，但第一版 UI 只管理默认账户；
- 保存买入、卖出、现金存入、现金取出、股息、费用、税费、费用退款、税费退款和开仓基线；
- 支持手动录入、粘贴表格和 Northstar 标准 CSV；第一版不解析截图，不假设 uSMART 或 IBKR 的私有导出格式；
- 从账本确定性派生现金、持仓、成本、已实现/未实现盈亏、股息和费用；
- 计算账户 TWR、XIRR、绝对盈亏和相对 SPY 表现；
- 实际买卖可以绑定已有 `decision_id + ticker`，但交易事实不能创建或修改决策；
- 纠错通过冲销和替代事件完成，不更新或删除旧交易。

### 2.3 子项目 C：可执行仓位引擎 V2

- 保存账户执行档案：是否支持碎股、最小股数增量、最低成交金额、现金缓冲、交易费用假设和调仓带宽；
- 把正式策略的目标权重转换成账户可执行的股数和美元计划；
- 严格限制可用现金、预期卖出收入、最低成交金额、整股规则、单股和行业上限；
- 低于调仓带宽或最低成交金额的动作变为 `hold`，不生成噪声交易；
- 无法买入一股的目标保留为现金，不把资金自动转给缺少正式目标的股票；
- 等权目标仍是正式基准；逆波动/风险预算只生成研究对照，必须通过现有固定 Judge、五场景回测和资本参考门槛后才能激活。

## 3. 非目标

- 不连接券商下单，不保存券商登录信息，不申请交易或出金权限；
- 不让 Agent 生成订单、修改账户事实、风险规则或正式目标权重；
- 不在本阶段扩大固定 60 只正式筛股池；持仓覆盖层继续按现有规则工作；
- 不提供司法辖区相关的报税结论；税费仅作为用户确认的账户现金流和绩效扣减；
- 不以 OpenBB、LEAN、Qlib 或 Riskfolio 替换 Northstar 当前主服务；独立引擎核验属于后续单独项目；
- 不把缺失数据补成中性分、零费用、零滑点或演示成功。

## 4. 总体架构

```text
正式数据快照 + 激活策略 + 资本证据
                  |
                  v
        DecisionReadinessService
                  |
    research_only / manual_actionable
                  |
                  v
当前账户账本 --> AccountProjectionService --> 持仓、现金、绩效
                  |
                  v
        ExecutionSizingService V2
                  |
       整股/碎股、现金、带宽、费用
                  |
                  v
       不可变 Today Decision V3
                  |
                  +--> 手工执行 --> 不可变交易事实
                                      |
                                      v
                           建议与实际执行核对
```

账户账本是账户事实的唯一权威；持仓表在账本启用后变成账本投影的兼容读模型。筛选、因子和策略版本仍是研究权威。ExecutionSizingService 只把已经存在的正式目标权重映射为可执行数量，不重新选择股票或发明第二套评分。

## 5. 子项目 A：正式结论真实性门禁

### 5.1 统一 readiness

新增 `DecisionReadinessService`，输出不可变的版本化结果：

```text
schema_version = 1
state = manual_actionable | research_only | unavailable
data_snapshot
factor_groups
strategy
capital_evidence
account
execution_profile
limitations[]
checksum
generated_at
```

固定判定规则：

- 没有 LIVE 快照、快照过期或无法生成筛选：`unavailable`；
- 正式动作依赖的股票缺少行情、公司行动或身份：该股票 `review`；
- 当前策略没有绑定的正式回测、固定 gates 或完整策略证据：全局 `research_only`；
- 质量/估值为空时，页面必须准确写成“当前两组正式截面因子”，不能称为完整四因子；如果激活策略声明依赖缺失组，则全局 `research_only`；
- 资本证据必须存在并绑定 checksum，但自然成熟度不足只降低独立的 `capital_state`，不阻止已经由完整正式策略、真实账户和硬风控生成的人工执行参考；
- 没有账户或执行档案时，可以显示目标权重和目标美元，不显示可执行股数；
- 只有数据、正式策略、账户和执行档案均满足动作自身要求时，才是 `manual_actionable`。它只表示可以供用户手工复核和执行，不表示 `capital_reference_ready`，更不授权自动交易。

Today、公司详情、研究页和 operations 状态都读取同一份 readiness checksum。前端禁止依据单个字段自行升级状态。

### 5.2 新闻调度器隔离

Alpaca News 回补超过页数、限流、断线或取消时：

- 当前来源进入 `degraded` 或打开 circuit；
- 保存安全原因码和下一次允许重试时间；
- 不让来源异常逃逸到 FastAPI lifespan shutdown；
- `stop()` 必须取消任务、等待有界时间并收集失败，最终完成应用关闭；
- 新闻失败不得阻止日线、账户账本、正式策略和备份流程。

### 5.3 Today Decision V3

现有 V2 记录保持只读。V3 增加：

- `readiness_checksum`；
- `execution_profile_checksum`；
- `account_projection_checksum`；
- `sizing_policy_id`；
- `research_target_*` 与 `executable_*` 两组明确字段。

研究目标表达策略想持有什么；可执行字段表达当前账户今天实际能完成什么。二者不得混用。`research_only` 时可执行股数和成交金额必须为 `null`，而不是零。

## 6. 子项目 B：真实账户交易账本

### 6.1 数据表

#### `investment_accounts`

- `id`、`name`、`base_currency`；
- `is_default`，第一版最多一个默认账户；
- `ledger_started_at`、`created_at`；
- 不保存券商用户名、密码、cookie、token 或账号全号。

#### `account_transactions`

- `id`、`account_id`、`occurred_at`、`settled_at`；
- `type`：`opening_position | opening_cash | buy | sell | cash_deposit | cash_withdrawal | dividend | fee | fee_refund | tax | tax_refund | split_adjustment | reversal`；
- `ticker`、`quantity`、`price`、`gross_amount`、`fees`、`taxes`、`currency`、`fx_rate_to_base`；
- `decision_id`、`decision_ticker`，仅允许绑定已经存在且股票一致的决策；
- `source`：`manual | standard_csv | legacy_opening_balance`；
- `external_ref_hash`，用于同一导入来源内防重，不保存原始账号；
- `reverses_transaction_id`；
- `checksum`、`created_at`。

交易行一经写入禁止 UPDATE/DELETE。`reversal` 必须引用同账户的已有非冲销记录，金额和数量由服务端确定性反向，不接受客户端自由填写。

#### `transaction_imports`

- 保存文件名的安全基名、文件 SHA-256、解析器版本、总行数、成功行数、拒绝行数和导入时间；
- 不保存上传文件原文；
- 同账户同 SHA-256 重复导入返回既有结果；
- 每个拒绝行只保存行号和安全原因码，不保存任意长原始文本。

#### `account_daily_snapshots`

- 每个已完成 XNYS 交易日每账户每投影版本一条，并标识当前权威版本；
- 保存现金、持仓市值、总资产、外部现金流、日收益、累计 TWR、SPY 基准值和投影 checksum；
- 可根据账本和冻结价格重建；已经发布的快照不可修改，修正交易后从修正时点生成新版本并保留旧版本。

### 6.2 账本投影

`AccountProjectionService` 按 `(occurred_at, created_at, id)` 稳定排序重放交易：

- 买入增加数量并减少现金；卖出相反；
- 费用和税费始终减少现金；退款增加现金；
- 股息增加现金并绑定股票；
- 存取款是账户外部现金流，不计为投资收益；
- 美股持仓允许多次买入，第一版使用 FIFO 计算已实现盈亏，同时保留加权平均成本供现有页面兼容展示；
- 任何时点不得产生负持仓；不允许融资和负现金，除非只是导入历史且同一结算日后续记录可以闭合，整批导入最终仍必须非负；
- 多币种交易必须提供正的 `fx_rate_to_base`，第一版基准货币固定 USD。

### 6.3 旧持仓迁移

不会伪造历史交易。首次启用账本时：

- 当前默认 LIVE 组合转换为一组 `opening_position`；
- 当前现金转换为 `opening_cash`；
- 时间取启用账本的明确时间，来源为 `legacy_opening_balance`；
- 该时间之前不计算账户历史绩效；
- 原 portfolio、position 和 Today V1/V2 记录继续只读，用于旧决策审计。

### 6.4 绩效

账户页新增：

- 总资产、现金、持仓市值；
- 已实现、未实现和总盈亏；
- 股息、费用、税费；
- TWR、XIRR、SPY 同期收益和主动收益；
- 按股票、行业和正式决策的收益贡献；
- “Northstar 建议”与“实际成交”差异：未执行、晚执行、数量偏差、成交价偏差和费用偏差。

没有足够日线或基准时保持 `null` 并显示缺失原因，不把零当作无收益。

## 7. 子项目 C：可执行仓位引擎 V2

### 7.1 执行档案

`account_execution_profiles` 保存版本化档案：

- `share_mode = whole | fractional`；
- `quantity_increment`；
- `minimum_order_notional_usd`；
- `cash_buffer_usd` 和 `cash_buffer_weight`，取两者较大值；
- `rebalance_band_weight`；
- `commission_fixed_usd`、`commission_bps`；
- `allow_unsettled_sale_proceeds = false`，第一版固定 false；
- `created_at`、`checksum`、`supersedes_id`。

系统不猜测券商能力。没有档案时，用户必须在持仓页选择“只支持整股”或“支持碎股”并确认其他默认值；确认前不显示可执行股数。

### 7.2 确定性执行计划

输入：

- 不可变研究目标权重；
- 当前账本投影；
- 冻结日线参考价；
- 执行档案；
- 硬风险政策。

处理顺序：

1. 校验所有身份和 checksum；
2. 先计算必须卖出/减仓的可执行数量；
3. 默认只有已结算现金可用于买入；仅当执行档案明确允许复用未结算卖出收入时，才加入预期卖出净收入；
4. 扣除现金缓冲和费用预算；
5. whole 模式按整数股向目标靠近，fractional 模式按 `quantity_increment` 向下取整；
6. 剩余现金只在原正式目标集合内，按每一美元带来的目标跟踪误差下降顺序分配；
7. 不突破目标权重、单股上限、行业上限或现金限制；
8. 低于调仓带宽或最低成交金额的动作取消；
9. 输出交易后的预测现金、权重、风险和剩余跟踪误差。

任何输入缺失、价格过期、现金不足或约束不可同时满足时 fail closed，并返回具体 limitation。不能通过负现金、借款、虚构碎股或降低费用绕过约束。

### 7.3 风险预算 Challenger

第一版只生成研究对照，不修改正式动作：

- 使用近 252 个交易日波动和 Ledoit-Wolf 收缩协方差；
- 生成等权、逆波动和受约束风险预算三套目标；
- 保持 long-only、无杠杆、单股和行业上限；
- 对权重、协方差窗口和成本做小范围扰动；
- 保存集中度、预期波动、风险贡献、换手、成本和跟踪误差；
- 只有经过现有因子/策略晋级、五场景、DSR/PBO、影子观察与人工激活，才可成为新的正式 `sizing_policy_id`。

如果新增 `scikit-learn`，只使用固定版本的 `LedoitWolf`；不自行重写收缩估计，不把 Riskfolio/CVXPY 加入主服务依赖。

## 8. API

### 8.1 账户

```text
GET  /api/v1/accounts/default
POST /api/v1/accounts/default/initialize
GET  /api/v1/accounts/{account_id}/transactions
POST /api/v1/accounts/{account_id}/transactions
POST /api/v1/accounts/{account_id}/transactions/import
POST /api/v1/accounts/{account_id}/transactions/{transaction_id}/reversal
GET  /api/v1/accounts/{account_id}/projection
GET  /api/v1/accounts/{account_id}/performance
GET  /api/v1/accounts/{account_id}/reconciliation
```

列表使用有界游标分页，默认最近 50 条，最大 200 条。所有写接口使用严格 DTO、幂等 checksum 和安全错误码。

### 8.2 执行档案与计划

```text
GET  /api/v1/accounts/{account_id}/execution-profile
POST /api/v1/accounts/{account_id}/execution-profile
GET  /api/v1/today/decision?mode=live
GET  /api/v1/today/decisions/{decision_id}/execution-plan
GET  /api/v1/research/sizing-challengers
```

`GET /today/decision` 保持兼容字段，同时新增严格的 `readiness` 和 `execution_summary`。旧客户端仍可读取 V2；新客户端不从旧字段推导可执行性。

### 8.3 错误码

- `account_not_initialized`
- `execution_profile_missing`
- `duplicate_transaction`
- `transaction_sequence_invalid`
- `insufficient_settled_cash`
- `negative_position`
- `decision_binding_invalid`
- `price_evidence_stale`
- `strategy_evidence_incomplete`
- `factor_groups_incomplete`
- `sizing_constraints_infeasible`
- `import_row_invalid`
- `provider_backfill_limited`

API 不返回数据库异常、供应商原始异常、文件原文、账号或环境变量。

## 9. 前端

### 9.1 我的持仓

保留现有视觉体系，页面顺序调整为：

1. 账户总览与 readiness；
2. 执行档案一次性设置；
3. 当前持仓与现金投影；
4. 导入交易/录入交易；
5. 交易历史；
6. 真实绩效与 SPY；
7. 建议与实际执行核对；
8. 现有风险、相关性和风险贡献。

现有“直接覆盖当前持仓”入口在账本启用后改名为“建立期初余额”，只允许一次。之后账户变化必须通过交易事件完成。

### 9.2 今日决策

动作卡同时展示：

- 研究目标权重和美元；
- 可执行买卖股数和预估金额；
- 舍入后权重；
- 未执行原因；
- 预计现金、费用和跟踪误差。

`research_only` 时顶部明确写“当前仅供研究复核”，可执行数量为空。页面不得用灰色小字隐藏关键限制。

### 9.3 移动端

- 390px 不横向溢出；
- 交易录入使用分组字段，不使用宽表格；
- 金额、股数、费用和日期都有明确标签；
- 冲销操作必须二次确认并说明不会删除原记录。

## 10. 安全与隐私

- 所有账户和交易数据仅保存在本机 runtime；
- 账户数据不得进入 TradingAgents、AutoQuant、通用 LLM prompt、新闻 AI 或遥测；
- Agent 只能读取脱敏的研究特征，不读取用户实际资产、成交、盈亏、现金和交易备注；
- CSV 内容只在请求内存和事务中解析，成功或失败后不落原文件；
- 备份继续加密/本机保存，并把新账本表纳入备份恢复验证；
- API 响应不返回外部引用原文、导入文件路径或任意备注。

## 11. 测试策略

所有行为按 TDD 实现。

### 11.1 领域测试

- 交易重放、FIFO、平均成本、股息、费用、税费和多币种；
- 冲销、重复导入、乱序输入和负持仓拒绝；
- TWR、XIRR、外部现金流和 SPY 对齐；
- whole/fractional 舍入、现金缓冲、费用、最小成交额和调仓带宽；
- 整数分配确定性、现金不为负、风险和行业约束；
- readiness 状态表和所有 fail-closed 分支。

### 11.2 迁移与不可变性测试

- 从空数据库升级两次；
- 从当前 0017 runtime 升级；
- 旧组合只生成一次 opening balance；
- 交易、导入、执行档案和日快照禁止更新/删除；
- 备份、恢复和 schema audit 覆盖新表。

### 11.3 API 与前端测试

- 严格解码、游标、幂等、错误安全和最大长度；
- 交易录入、CSV 导入、冲销、执行档案和绩效页面；
- Today 在 manual_actionable/research_only/unavailable 下的不同呈现；
- 桌面与 iPhone E2E；
- 没有 demo 回退，没有自动下单控件。

### 11.4 真实验收

- 在生产 runtime 的副本上迁移并重建当前持仓；
- 用已知小型交易序列人工核对现金、数量、成本、盈亏和 TWR；
- 用当前账户验证整股模式不会返回不足 1 股的可执行建议；
- 验证应用停止时即使 Alpaca News 回补失败也能干净退出；
- 验证正式证据 partial 时股数为空，修复并满足后才重新出现；
- 全部现有后端、前端、E2E、Ruff、类型检查、生产构建、密钥扫描和空库升级必须通过。

## 12. 发布顺序

1. 子项目 A：readiness、V3 合同骨架和新闻关闭隔离；
2. 子项目 B：账户账本、迁移、投影、绩效和账户 UI；
3. 子项目 C：执行档案、确定性股数计划和 Today 集成；
4. 风险预算 Challenger，仅研究展示；
5. 在生产 runtime 副本完成迁移与回滚演练；
6. PR CI 全绿后人工合并；
7. 更新本机常驻服务并执行真实只读验收。

每个子项目都可以单独回滚代码，但数据库事件不删除。若新链路失败，继续服务最近一份完整旧决策并明确标为旧版本；不得降级到 demo 或伪造新交易事实。

## 13. 验收标准

- 在线来源或正式策略不完整时，系统不再输出看似可执行的精确股数；
- Alpaca News 回补错误不会导致应用关闭失败；
- 用户可以建立期初余额、录入和导入真实交易并冲销错误；
- 当前持仓、现金和绩效能够完全由账本重建；
- 页面显示 TWR、XIRR、SPY、盈亏、股息、费用和税费，缺失保持空；
- 每笔实际成交可以选择绑定当时的不可变决策；
- 整股账户不会获得碎股建议，资金不足时保留现金；
- 所有动作满足现金、费用、最小成交额、带宽、单股和行业限制；
- 等权基准不会被未验证的风险预算模型替换；
- 账户数据不会进入任何生成式模型；
- 全量自动测试和生产 runtime 副本验收通过后才允许发布。
