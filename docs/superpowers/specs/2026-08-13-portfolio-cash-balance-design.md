# 持仓现金余额与今日决策设计

## 目标

允许用户在“我的持仓”中填写该组合尚未投资、可用于配置美股的美元现金，使“今日决策”按真实可配置资产计算建议买卖股数和金额。用户未填写余额时，系统必须保持当前计算结果，不推测账户现金，也不制造默认值。

## 口径与产品边界

- 字段含义是“可用美元现金（USD）”，不包含股票持仓市值，也不是券商账户净资产。
- `null` 表示用户未提供余额；此时继续采用现有逻辑：可配置资产等于持仓市值。
- `0` 表示用户明确没有可用现金，必须与 `null` 区分。
- 现金余额只能是有限的非负数，按美元金额输入和展示。
- 余额随组合保存，而不是全局设置；不同组合可以有不同余额。
- 现金参与资产配置与调仓金额计算，但不进入股票波动率、Beta、相关性和行业集中度等风险统计。
- 系统仍然只给出研究建议，不创建订单、不连接券商、不自动执行交易。
- 本期不做多币种换汇、多券商账户、出入金流水、冻结资金和交易结算状态。

## 方案选择

采用“组合保存可用现金”的方案：在 `portfolios` 增加可空的美元现金字段，由持仓导入接口一起写入。

没有采用以下方案：

1. **让用户填写账户总净资产。** 系统需要再减去持仓市值推算现金，容易因价格时点不一致产生负数或重复计算。
2. **把余额存成全局配置。** 当前默认组合可能被替换，而且未来会有多账户；全局余额无法与具体持仓快照对应。
3. **只在浏览器临时保存。** 后端今日决策无法得到同一口径，刷新页面后也会丢失，不能形成可审计的决策输入。

## 数据模型与迁移

`PortfolioORM` 新增可空整数列 `cash_balance_cents`，API 仍使用 `cash_balance_usd`。采用整数美分持久化，避免二进制浮点让已保存余额出现尾差。数据库迁移满足：

- 旧组合迁移后为 `NULL`，所以结果与迁移前一致；
- 数据库层增加非负约束；
- 应用层拒绝 `NaN`、正负无穷、负数、超过两位小数和大于 1 万亿美元的金额；
- 导入新组合时保存该值，读取默认组合和组合分析时原样返回 `number | null`；
- `created_at` 与 `updated_at` 行为保持现有组合导入语义。

请求金额先用十进制定点数验证，再转换为整数美分；响应转换为美元数值。为保证未填写余额时与现有结果兼容，已有调仓字段继续保留当前计算精度；前端统一按美元两位小数显示。新增的预计现金若只因浮点运算落在半美分以内，则归一为 `0`。

## API 合约

`POST /api/v1/portfolio/import` 的请求增加：

```json
{
  "name": "我的组合",
  "cash_balance_usd": 1250.5,
  "positions": [
    {"ticker": "AAPL", "shares": 1, "cost_basis": 200}
  ]
}
```

`cash_balance_usd` 可省略或为 `null`。组合导入响应、`GET /api/v1/portfolio/default`、组合分析以及今日决策中的组合对象都返回该字段。

今日决策的 `rebalance` 增加：

- `holdings_value`：股票持仓市值；
- `cash_balance_usd`：用户填写的余额，未填写时为 `null`；
- `cash_used_for_planning`：实际用于计算的现金，未填写时为 `0`；
- `account_value`：持仓市值加实际参与计算的现金；
- `projected_cash_after`：按全部建议卖出和买入计算后的预计现金；
- `balance_basis`：`provided_cash` 或 `holdings_only`，让界面明确说明计算口径。

为兼容当前前端及其他消费者，已有 `portfolio_value` 字段继续表示股票持仓市值，不悄然改变含义。

## 今日决策计算

定义：

```text
holdings_value = Σ(current_shares × reference_price)
planning_cash = cash_balance_usd if cash_balance_usd is not null else 0
account_value = holdings_value + planning_cash
current_account_weight[ticker] = current_value[ticker] / account_value
target_value[ticker] = account_value × target_weight[ticker]
target_cash_value = account_value × target_cash_weight
dollar_delta[ticker] = target_value[ticker] - current_value[ticker]
share_delta[ticker] = dollar_delta[ticker] / reference_price[ticker]
recommended_sell_value = Σ max(-dollar_delta, 0)
recommended_buy_value = Σ max(dollar_delta, 0)
projected_cash_after = planning_cash + recommended_sell_value - recommended_buy_value
```

目标股票和现金权重来自现有受约束目标组合。若模型保留目标现金权重，目标现金金额同样以 `account_value` 为基数。因此完整目标权重相加为 100% 时，理论上的 `projected_cash_after` 等于目标现金金额；仅允许由金额和碎股舍入产生的微小误差。

买入建议不得超过 `planning_cash + recommended_sell_value - target_cash_value`。现有目标组合保证股票权重与目标现金权重之和不超过 100%；若该领域约束被破坏，后端应拒绝生成决策而不是返回资金不可执行的建议。美分舍入产生的差额统一归入 `projected_cash_after`。

组合风险分析中的股票权重仍按股票持仓市值计算，以保持波动率、Beta、相关性与集中度定义稳定；今日动作中的 `current_weight`、`weight_delta`、目标金额和目标股数则以账户总资产为分母。页面必须分别说明这两个口径，避免把现金误认为股票风险暴露。

## 页面设计

### 我的持仓

在组合名称附近新增独立字段“可用美元现金（USD）”：

- 可留空，辅助文案说明“仅填写尚未投资的现金，不要填写账户总资产”；
- 接受 `0`，不以空字符串代替；
- 保存时与当前持仓一起提交；
- 再次进入页面时回填最近 LIVE 组合保存的余额；
- 持仓诊断区显示“持仓市值 / 可用现金 / 账户总资产”；未填写时显示“现金未填写”，而不是 `$0`。

### 今日决策

调仓摘要按优先级展示：

1. 账户总资产；
2. 持仓市值；
3. 可用现金；
4. 建议卖出；
5. 建议买入；
6. 预计调仓后现金。

未填写余额时，保留现有结果并显示“按持仓市值计算，未计入额外现金”。填写后显示“已计入可用现金”。每条动作继续展示真实建议股数、美元金额和目标仓位，不增加交易执行控件。

## 数据流

1. 用户在持仓确认区输入可用美元现金并保存。
2. 前端把 `number | null` 与组合名称、持仓行一同发送。
3. `PortfolioService` 校验并持久化余额。
4. `PortfolioService.default` 和 `analysis` 返回同一组合的余额。
5. `TodayDecisionService` 在现有快照一致性保护内读取该余额。
6. 调仓计算使用 `holdings_value + planning_cash`，生成动作与资金汇总。
7. 页面依据 `balance_basis` 解释口径并展示预计剩余现金。

## 错误与兼容处理

- 空字符串由前端转换为 `null`；后端不接受字符串金额。
- 负数、非有限数和超限金额返回结构化 `422 validation_error`。
- 旧数据库执行 `db-upgrade` 时安全增加可空字段；全新数据库直接创建最新结构，迁移前已有组合不被改写。
- 读取旧组合的 `NULL` 余额时走 `holdings_only`，其每条动作、股数和金额必须与当前版本一致。
- 余额填写失败不应清空或覆盖上一份有效组合。
- 缺少价格或快照不一致时继续使用现有安全错误边界，不用缓存价格伪造决策。

## 测试与验收

1. API 接受省略、`null`、`0` 和正常正数，拒绝负数、非有限数和超限数。
2. 数据库从上一版本升级后，旧组合余额为 `NULL`；升级、降级、再升级均通过。
3. 默认组合和组合分析完整返回余额，LIVE/DEMO 组合不串用。
4. 未填写余额的今日决策与当前固定夹具逐字段一致。
5. 填写余额后，账户总资产、目标金额、股数差额、买卖合计和预计现金符合公式。
6. 显式余额 `0` 使用 `provided_cash`，但数值结果与无额外现金相同。
7. 任意建议的总买入不超过可用现金加总卖出再减目标保留现金，且预计现金不为实质负数。
8. 持仓页可输入、清空、保存并回填余额，错误输入有可访问的就地提示。
9. 今日页清楚区分持仓市值、现金与账户总资产；桌面和手机均无横向溢出。
10. 后端测试、迁移测试、前端测试、类型检查、生产构建、密钥扫描和实际浏览器验证全部通过。

## 成功标准

用户能够把真实的未投资美元现金纳入组合，今日决策据此给出资金上可执行的建议股数和美元金额；未填写余额的用户不会看到任何行为或结果变化。
