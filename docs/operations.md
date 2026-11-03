# 本地运行与维护

macOS Apple Silicon 私人安装包的构建、空数据库启动、随机端口认证和第二台实体 Mac 验收流程见 [Northstar 私人测试版验收](desktop-acceptance.md)。该流程把 CI fixture、构建机安装包验收和真实数据验收分开记录，不能用其中一层代替另一层。

## 首次安装

要求 Python 3.12、Node.js 22+。在项目根目录执行：

```bash
python3.12 -m venv backend/.venv
make install
cp .env.example .env
make db-upgrade
make demo
make verify
```

如果系统没有 `python3.12`，可把第一条中的解释器替换为本机 Python 3.12 绝对路径。

## 启动网页

打开两个终端，均位于项目根目录：

```bash
make api
```

```bash
make web
```

访问 `http://127.0.0.1:5173`。网页默认进入 LIVE；首次没有通过正式数据权威校验的快照时，页面必须显示具体阻断，不能回退到演示数据冒充真实结果。演示数据只用于开发测试和显式离线验收。

## 正式数据源配置

1. 在 [Alpaca](https://app.alpaca.markets/signup) 注册账号并创建 Market Data API key，把 key 写入本地 `.env` 的 `ALPACA_API_KEY` 与 `ALPACA_SECRET_KEY`。正式日线证据固定请求 `feed=sip`，但只请求已结束且距当前至少 15 分钟的历史时段；Alpaca Basic 免费凭据可用于这条收盘后链路，不需购买实时 SIP。如在 15 分钟限制窗口内返回 403，系统会标记为可重试的延迟限制；窗口外的 402/403 才记为真实 entitlement 缺失。
2. 在 [Finnhub](https://finnhub.io/) 创建免费 key，写入 `FINNHUB_API_KEY`。同一密钥同时服务个股新闻与报价；报价层启动时先取得 REST 快照，再为 Alpaca 未覆盖的股票建立独立 WebSocket，最多 50 个代码。
3. 在 [Massive](https://massive.com/dashboard/signup) 注册 Stocks Basic/free key，写入 `MASSIVE_API_KEY`。正式链路只对当前决策股票池加 SPY/QQQ 抓取最近 729 个自然日的未复权日线，与 Alpaca raw 同窗口逐 OHLCV 核验；同时保存 Massive splits/dividends 原始页核验公司行动。十年主历史仍来自 Alpaca SIP raw/all 双视图。客户端默认按免费层 5 次请求/分钟串行节流，不会把 Massive 的两年范围描述成十年覆盖。可选的 `TWELVE_DATA_API_KEY` 只用于盘中报价补充和出现拆股候选时的 raw/splits 调整核验，不属于正式八源集合，也不能替代 Massive。
4. SEC 无需 API key，但自动访问必须可识别。在 `SEC_USER_AGENT` 填写 `Northstar your-email@example.com` 一类的“应用名 联系邮箱”，不要伪造浏览器 User-Agent。
5. Nasdaq Trader、Wikimedia S&P 500 修订历史和 U.S. Treasury 日利率无需 API key，但仍要逐来源核对官方条款并登记用途授权。Wikimedia 会同时固定分析时点的当前成分页与历史变更页 revision，逐页记录标题、时间和内容哈希，兼容只有新增或只有移除的真实变更，再用历史月末 revision 复核；市场风险由 Alpaca 的 SPY 复权收盘价确定性计算 RV20，不读取 CBOE VIX。Yahoo、CBOE 与 FRED 都不是新 v2 正式快照来源。

`.env` 已被 Git 忽略；不要把密钥写进源码、截图、日志或前端 `VITE_*` 变量。检查配置状态时访问：

```bash
curl -s http://127.0.0.1:8000/api/v1/providers/status
node scripts/verify-no-secret.mjs
```

状态接口只显示 `configured`、健康状态、更新时间、分配数量和说明。要关闭某个实时源，停止 API、清空对应 Alpaca 或 Finnhub key 后重新启动；不需要删除数据库或快照。`NORTHSTAR_E2E_QUOTES`、`NORTHSTAR_E2E_HOLDINGS` 与 `NORTHSTAR_E2E_HOLDING_FAIL_ONCE` 只供自动化测试使用，生产和个人研究运行都不应设置。

完成配置后的推荐顺序：

```bash
cp .env.example .env
make db-upgrade
make live
make api
make web
```

### 数据许可与用途授权

密钥只能证明“能够访问”，不能证明“允许缓存、衍生和回测”。第一次正式刷新前，每个 provider 都必须完成两步，且由用户本人对条款内容负责：

1. 保存或下载当前官方条款，在本机计算 SHA-256；调用 `POST /api/v1/research/capital-readiness/data-license-attestations`，明确声明该 provider 允许本人私人研究，并填写条款官方 HTTPS 地址和复核到期时间。
2. 使用返回的 `id` 调用 `POST /api/v1/providers/data-authority/grants`，逐 dataset 限定 `live_decision`、`historical_backtest`、`raw_storage`、`derived_storage` 权限。接口只允许引用仍有效且 provider 完全一致的用户声明。

许可声明可以在“研究总览 → 资本参考 → 补充缺失的数据许可凭据”中保存，也可以调用接口。下面只展示字段结构；尖括号内容必须替换为本人实际核对的条款信息，不能照抄为证明：

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/research/capital-readiness/data-license-attestations \
  -H 'Content-Type: application/json' \
  --data '{
    "provider": "alpaca_sip",
    "terms_url": "<官方条款的 HTTPS 地址，不带查询参数>",
    "document_checksum": "<本人保存的条款文件 SHA-256，共 64 位小写十六进制>",
    "expires_at": "<下次人工复核时间，例如 2027-08-27T00:00:00Z>",
    "private_research_permitted": true
  }'
```

记录响应中的 `id` 后，再为实际 dataset 创建用途授权；权限必须与下表一致，不能为了通过验收扩大条款未允许的用途：

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/providers/data-authority/grants \
  -H 'Content-Type: application/json' \
  --data '{
    "provider": "alpaca_sip",
    "dataset": "us_equity_daily_bars",
    "license_attestation_id": "<上一步返回的 64 位 id>",
    "permissions": ["live_decision", "historical_backtest", "raw_storage", "derived_storage"]
  }'
```

正式刷新只接受以下八个来源/数据集，集合必须完全一致；多一个旧来源或少一个正式来源都会阻止新快照发布：

| provider | dataset | 最低用途权限 |
| --- | --- | --- |
| `alpaca_sip` | `us_equity_daily_bars` | LIVE、历史回测、原始存储、衍生存储 |
| `massive_bars` | `us_equity_daily_bars` | LIVE、历史回测、原始存储、衍生存储 |
| `alpaca_corporate_actions` | `us_equity_corporate_actions` | LIVE、历史回测、原始存储 |
| `massive_corporate_actions` | `us_equity_corporate_actions` | LIVE、历史回测、原始存储 |
| `nasdaq_trader` | `us_equity_listings` | LIVE、历史回测 |
| `sec_edgar` | `company_facts` | LIVE、历史回测；有原始存储授权时保存原文页 |
| `wikimedia_sp500` | `historical_membership` | LIVE、历史回测、原始存储、衍生存储 |
| `us_treasury` | `daily_rates` | LIVE、历史回测、原始存储、衍生存储 |

推荐在网页“更多 → 正式数据授权”操作：先点“刷新全部官方条款”，逐项核对 provider、dataset、权限、官方 HTTPS URL、抓取时间和 SHA-256。八个复选框默认都不勾选；只有本人阅读后逐项勾选并确认，系统才创建不可变许可声明与用途授权。检查当前状态和分批进度：

```bash
curl -sS http://127.0.0.1:8000/api/v1/providers/data-authority/requirements
curl -sS http://127.0.0.1:8000/api/v1/providers/data-authority/status
```

`license_missing` 表示尚未确认；`reauthorization_required` 表示条款校验和变化或授权到期；`rate_limited` 表示已保存进度并会自动续跑；`bootstrap_in_progress` 表示历史证据仍在分批落盘；`schema_changed`、`evidence_mismatch`、`point_in_time_incomplete` 必须修复对应证据，不能通过重试、切换 Demo 或引入旧来源绕过。

不要复制示例 checksum 作为真实证明，也不要在 URL、请求体、终端历史或截图中写入 API key。条款变化或证明到期后必须新增不可变声明和授权；不能修改旧记录。

## 持仓外股票数据覆盖

真实持仓可以包含固定 60 只研究池之外的有效美国上市股票。这里是独立的“持仓覆盖层”，不会把股票加入固定筛股池，也不会重排已经发布的四因子榜单。固定池股票继续读取当前 LIVE 快照；只有池外持仓才新增本机记录。

池外持仓依次经过以下阶段：

| 阶段 | 含义 | 失败后的处理 |
| --- | --- | --- |
| `验证代码` | 用 Nasdaq Trader 核对代码、活跃上市状态、交易所与公司身份 | 无效或已退市代码不进入分析；来源临时失败可重试 |
| `同步行情` | 优先读取 Yahoo 调整后日线；Yahoo 不可用且已配置 `MASSIVE_API_KEY` 时改用 Massive 日线 | 至少需要 253 个有效交易日；不足时明确显示，不补 demo 或手填价格 |
| `同步基本面` | 已配置 `SEC_USER_AGENT` 时读取 SEC EDGAR；不可用时保留价格证据并标记部分可用 | 不用当前网页值或 demo 补洞；可在 SEC 恢复后重试 |
| `同步新闻` | 当前持仓并入 live 新闻股票池，按现有免费新闻来源刷新 | 新闻健康与行情同步分别展示；新闻失败不改变因子或目标仓位 |
| `生成专项分析` | 在冻结的固定 60 横截面上计算影子分数、影子排名与受约束目标资格 | 因子覆盖低于 70% 或证据不足时进入专项复核 |
| `数据准备完成` | 本轮证据已写入不可变持仓快照，可供组合风险与今日决策读取 | 后续刷新失败仍保留上一份有效快照并显示失败状态 |

操作规则：

- 保存发生在同步之前。新持仓会立即留在本机组合中，并显示每只股票的独立状态；同步失败不会悄悄删掉已输入的持仓。
- `Yahoo` 是池外持仓日线主源；`Massive` 只在 Yahoo 日线不可用时降级补充。Massive 免费套餐的历史深度、请求额度和许可可能变化，配置 key 不代表一定覆盖 253 个交易日。
- SEC 基本面是可选的当前研究证据，不是点时基本面历史，因此不能据此声称历史回测已消除前视偏差。
- 至少 253 个有效调整后交易日是价格因子门槛；四组因子有效覆盖必须达到 70% 才可能形成数值化目标。通过门槛也只表示进入与固定 60 相同约束下的目标计划，不承诺收益。
- 不合格持仓保留当前权重并显示“专项复核”。今日决策的目标权重、目标金额和目标股数保持空值，不显示 `$0` 清仓占位，也不会自动生成退出。
- 每只股票的最后成功快照不可变。新请求失败时页面显示失败阶段和安全错误码，组合分析仍可读取上一份有效数据，并把同步状态标成失败或部分可用；点击“重试”只启动新的有界任务。
- 当前组合决定 `is_holding`。移除池外持仓后，它不再出现在持仓新闻范围和今日决策；历史快照留在本机供审计，但公开新闻导出会移除池外持仓身份及全部私人持仓标记。
- 本功能不会将股票加入固定 60、不会修改新闻以外的筛股/因子/信号记录，也不存在券商连接、订单表、订单服务或下单 API。页面中的美元和股数仅是基于已填写现金与最新有效复权收盘价的研究建议，执行前必须人工按实时行情复核。

常用检查：

```bash
curl -s http://127.0.0.1:8000/api/v1/portfolio/default
curl -s http://127.0.0.1:8000/api/v1/portfolio/PORTFOLIO_ID/sync
curl -s http://127.0.0.1:8000/api/v1/news/events?mode=live&scope=holdings
curl -s http://127.0.0.1:8000/api/v1/today?mode=live
```

若状态为 `history_unavailable`，先等待 Yahoo/Massive 限流窗口恢复，再点击一次重试；不要删除 `runtime/`。若为 `history_insufficient`，说明当前可用供应商确实没有达到 253 个有效交易日，增加重试频率不会产生缺失历史。若为 `identity_unavailable`，先检查 Nasdaq Trader 网络/格式；`invalid_ticker` 与 `inactive_listing` 不应靠关闭校验绕过。

## 策略验证状态与处理

### 资本参考操作顺序

正式候选完成后，在研究总览按以下顺序操作；任何一步不可用都应先修证据，不要重跑到偶然成功：

1. 查看“缺失的数据许可来源”。逐来源核对供应商当前官方条款是否明确允许本人私人、非再分发研究；下载或保存条款原文，在本机计算 SHA-256，然后填写官方 HTTPS 地址、checksum 和到期时间。不能填 API key、带 token 的 URL 或营销页面，也不能把该声明扩张解释为客户展示/再分发许可。
2. 运行 Qlib 复核。成功必须是固定 Python 3.12、Qlib 0.9.7、Alpha158 线性模型和 20 个固定 LightGBM 种子的完整结果；`缺少公司行动`、`缺少真实 VWAP`、`历史不足` 与 worker 错误分别展示，不会互相伪装。
3. 录入真实成交校准样本。只接受数据库中已有、同正式策略的 LIVE `add` 信号；实际时间必须落在信号决策之后且不晚于下一交易日收盘。该接口不创建信号、不接受参考价覆盖、不连接券商。
4. 重新评估资本参考。确认 DSR、PBO、三类市场状态、历史门槛和影子样本都通过。月频策略至少自然积累 20 次调仓和 420 个交易日，不能通过一次调仓内的多只股票凑数。

Qlib 或 AutoQuant 本地工作进程中断后，重新提交相同 authority 会按 request checksum 和 fsync 后的原子目录恢复；内容冲突、软链接、硬链接、越界成员和残缺 JSON 会 fail closed。不要手工修改 `runtime/quant-research`、`runtime/capital-reference` 或数据库中的不可变记录。

正式 v2 快照把十年 Alpaca SIP 原始股票日线、最近两年 Massive 未复权核验日线、Alpaca/Massive 公司行动、Nasdaq 上市身份、SEC 点时事实、Wikimedia 点时成员、Treasury 利率、SPY RV20 计算结果和八份用途授权绑定到同一不可变 authority。Massive 核验范围固定为当前决策股票加 SPY/QQQ，并把起止日和股票数写入收据；池外持仓的 Yahoo/Massive 兼容读取仍是单独覆盖层，不能自动获得 v2 正式 authority。若资本参考显示缺少真实 VWAP、公司行动或点时证据，应运行本页的权威验收器定位 receipt 或授权，不得隐藏阻断。

研究页的“策略可信度”是唯一就绪状态，不得根据 CAGR 或 Sharpe 自行推断可用性。Price Baseline V2 与当前四因子筛选分开运行；后者仍依赖当前质量/估值快照，尚未完成 SEC 点时基本面历史验证。

| 状态 | 含义 | 操作员应做什么 |
| --- | --- | --- |
| `blocked` | 历史股票池或价格规范化等硬性前提失败 | 停止回测；先运行 `make live` 并查看快照清单和失败检查，不得切换 demo 冒充 live |
| `unvalidated` | 当前 LIVE 快照尚无匹配的 Price Baseline V2 结果 | 在研究页运行“价格策略 V2”，或执行 `backend/.venv/bin/python -m us_stock_quant.cli backtest --mode live` |
| `research_only` | 回测可复现，但退市价格覆盖、信号结果或其他检查仍受限 | 只用于研究和复核限制；不得解释为买卖指令或实盘资格 |
| `paper_ready` | 历史检查通过且成熟 LIVE 信号结果达到门槛 | 只进入隔离的模拟观察与人工复核；仍不得自动下单或承诺收益 |

新 v2 快照的历史成员来自分析时点之前的 Wikimedia 当前成分页与历史变更页两份固定 revision；每份来源独立保留 revision、时间、页面标题和原始内容哈希，并逐月用当时 revision 的成分表复核重建连续性。`data/reference/sp500-source.json` 仅用于读取既有 v1 artifact；不得用于生成新的正式 authority。修改 Wikimedia 解析或重建逻辑后运行：

```bash
PYTHONPATH=backend/src backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_wikimedia_sp500_provider.py \
  backend/tests/domain/test_universe_history.py \
  backend/tests/application/test_data_coordinator.py -q
make live
```

新参考只生成新快照，不能改写既有快照或策略证据。历史成员的每个 session/ticker 都必须在 Alpaca SIP 正式面板中有价格；缺少退市价格会令 `universe_coverage` 失败。自动闭合 1/5/20 日 LIVE 信号结果和 SEC accepted-at/available-at 点时事实链均已实现，但只有权威验收器通过的活动快照才能作为正式输入。

`make live`、`refresh-live` CLI 和网页的 LIVE 数据刷新复用同一完整流程：同一运行目录的刷新由进程内与文件锁串行化，候选快照提升后生成筛选，并在一个数据库事务内检查月末批次、结算已到期结果。任一步失败会恢复上一份 active 快照，且本轮信号/结果事务不会留下半成品；若快照文件已成功提升但数据库提交失败，内容完全一致的重试会复用该快照，内容冲突则拒绝覆盖。仅在最新完成交易日是美股交易月末时生成一个 Price Baseline V2 批次；同一策略、模式、月末交易日和参数只保留第一次成功观察，重复刷新不会增加“独立批次”。非月末没有新批次是正常结果；页面按钮“检查月末价格信号”也只执行相同幂等检查。不要为了让日记非空而切换 demo、修改系统日期或手填结果。

运行一次完整刷新后可安全检查证据数量，不读取密钥：

```bash
sqlite3 runtime/quant.sqlite3 \
  "SELECT strategy, mode, COUNT(*) FROM signal_batches GROUP BY strategy, mode;"
sqlite3 runtime/quant.sqlite3 \
  "SELECT horizon, COUNT(*) FROM signal_outcomes GROUP BY horizon ORDER BY horizon;"
```

每个自然月最多产生一个 LIVE 观察批次；第 20 个批次还需再经过 20 个真实交易日才成熟。因此 20 批门槛通常至少需要约 20 个月。达到门槛后重新运行 Price Baseline V2 回测以生成引用最新成熟计数的新证据；不得直接修改旧 `strategy_evidence`。只有原始参考价、同快照计算基准价、SPY 收益和结算快照均存在的 20 日结果才计入成熟；升级前遗留的空审计字段不会计数。精确 XNYS 目标日缺价格时保持待观察，不会顺延，数据库中的信号和结果禁止 UPDATE/DELETE。

系统没有券商订单表、订单服务或下单 API。所有状态都只是研究证据；面向客户、私募或真实资金前，还要完成数据许可、模型验证、模拟观察、合规和独立人工审批。

## 因子研究、策略晋级与回滚

研究工作台的四个页签分别展示运行总览、因子版本、固定回测和策略版本。正式流程是：启动 Agent 研究 → 人工批准运行 → Agent 在开发数据内提出结构化因子 → 固定 Judge 登记每一次尝试 → 编译候选策略 → 固定五场景组合回测 → 人工申请启用 → 下一次成功 LIVE 刷新原子发布。Agent 不能修改门槛、成本、purge/embargo、最终 252 日留出集、硬风险规则或试验计数。

自动因子生命周期完成后，可用只读验收器复核已经落盘的权威记录；它不会重跑模型、回测或数据抓取，也不会读取或输出密钥：

```bash
backend/.venv/bin/python scripts/verify-factor-lifecycle.py \
  --mode live \
  --runtime runtime \
  --run-id <研究运行 ID> \
  --max-rounds 15 \
  --negative-control-evaluation-id <随机噪声负对照评估 ID> \
  --output /private/tmp/northstar-factor-lifecycle.json
```

`--max-rounds` 默认是 15，可在 3–20 之间设置，并且必须与落盘运行的锁定值一致。`--negative-control-evaluation-id` 在正式验收时应提供：该评估必须是随机噪声负对照、结论必须为 `blocked` 或 `failed`，并且已经进入不可修改的失败因子库；未提供时，报告会明确把负对照门禁标为“未请求”，不会伪装成已验证。

报告包含上下文与数据 checksum、因子/评估/策略/回测/trial/lifecycle ID、固定五情景、SPY 与点时可投资等权双基准、负对照门禁、active strategy 前后 checksum、同一决策快照 ID，以及可选安装包 checksum。只有 `verified=true` 才表示这条既有记录的结构和权威绑定完整；它不等于因子必然盈利，也不绕过影子期限和人工激活。

工作日美东收盘后的 `.github/workflows/factor-lifecycle-nightly.yml` 只做有界真实来源诊断，不调用模型、不生成交易结论。其脱敏报告把失败固定分成 `authentication`、`entitlement`、`rate_limit`、`provider_outage`、`stale_data` 和 `product_defect`；外部额度或权限阻断会保留为真实状态，绝不改用 Demo。可在本机使用自己的环境配置执行严格验收：

```bash
backend/.venv/bin/python scripts/verify-official-providers.py \
  --project-root . \
  --output /private/tmp/northstar-provider-acceptance.json \
  --strict
```

该命令会消费少量供应商请求额度；输出只含来源名、行数、最新交易日、收据 checksum 和安全错误码。Massive 是正式快照最近两年的独立次证据，不能替代 Alpaca SIP 十年主证据，也不能绕过数据许可授权。

诊断中 `authentication` 表示密钥无效或认证失败（HTTP 401），`entitlement` 表示密钥有效但套餐或数据权限不足（HTTP 402/403）。两者不能合并，也不能用缓存、IEX 或演示数据掩盖。

“申请启用”成功后页面只显示“等待下一次 LIVE 刷新”，此时 Today 决策和正式策略仍是旧版本。刷新成功后，`/api/v1/research/overview` 返回新的 `active_strategy.activation_id`，页面才显示新的当前正式策略和“申请回滚”。回滚请求也不会立即改变指针；下一次成功 LIVE 刷新才重新启用 `replaced_strategy_version_id`。刷新、激活或回滚中任一步失败，旧活动快照、筛选、信号批次、Today 决策和正式策略一起保留，pending 请求可安全重试，既有历史记录不可修改。

常见安全错误：

| 代码 | 含义 | 操作 |
| --- | --- | --- |
| `judge_gate_failed` | 候选没有通过全部固定门槛 | 查看失败门槛；不能人工覆盖 |
| `stale_evidence` | 数据、正式策略或锁定证据在请求前发生变化 | 重新读取版本和 diff，再提交新请求 |
| `activation_conflict` | 另一个请求或刷新先改变了正式指针 | 刷新研究页；确认当前正式 activation 后重试 |
| `live_refresh_failed` | 发布链任一步失败或启动一致性检查失败 | 保留 runtime；修复数据源/磁盘问题后重试，不删库、不切 demo |

启动 API 时会检查 `active_strategy`、活动 LIVE `data_snapshots`、最新 LIVE `screenings` 和 `today_decisions` 的 snapshot/session/strategy identity。若 `/api/v1/data/status?mode=live` 返回 `live_refresh_failed`，先停止写入并备份整个 `runtime/`：

```bash
cp -a runtime "runtime-backup-$(date +%Y%m%d-%H%M%S)"
sqlite3 runtime/quant.sqlite3 "PRAGMA integrity_check; PRAGMA foreign_key_check;"
```

备份必须同时包含 `quant.sqlite3`、可能存在的 `quant.sqlite3-wal`/`quant.sqlite3-shm`、`snapshots/`、`research-contexts/` 和策略回测 artifact；不要只复制一个已打开的 SQLite 主文件。优先在 API 停止后复制。孤立的候选快照和研究暂存目录由确定性恢复流程按所有权 marker、journal 和内容校验值清理；不要手工把它们改名为正式目录。若数据完整性检查失败，保留原目录供审计，从最近一次完整备份恢复后再运行 `make db-upgrade` 和 `make live`。

策略研究只生成因子、策略、回测、激活和人工执行建议。仓库没有 broker/order port，也不会向 Alpaca、IBKR 或其他券商提交订单；浏览器验收会明确失败任何 `/order` 或 `/broker` POST。

## 新闻与事件中心配置

新闻中心有九个独立来源；配置了凭据只代表“已配置”，真实可用性仍以运行结果、权限和来源健康为准。

| 来源 | 用途 | 本地/GitHub Secrets 环境变量 |
| --- | --- | --- |
| Alpaca News | 股票新闻、可用时流式接收与 REST 补齐 | `ALPACA_API_KEY`、`ALPACA_SECRET_KEY` |
| SEC EDGAR | 申报、正式事项与权威原始文件 | `SEC_USER_AGENT`，格式为“应用名 联系邮箱” |
| Finnhub Company News | 个股新闻交叉验证 | `FINNHUB_API_KEY` |
| Marketaux | 批量市场新闻、实体映射补充 | `MARKETAUX_API_TOKEN` |
| Alpha Vantage News & Sentiment | 主题、市场与情绪补充 | `ALPHA_VANTAGE_API_KEY` |
| GDELT | 全球媒体、监管与地缘事件发现 | 无 |
| Yahoo Finance News | 个股新闻辅助、无 SLA | 无 |
| Federal Reserve RSS | 货币政策、讲话和官方发布 | 无 |
| openFDA | 医药、器械召回与安全事件 | 无 |

可选新闻 AI 使用 `NEWS_AI_BASE_URL`、`NEWS_AI_API_KEY`、`NEWS_AI_MODEL`。这组配置只服务事件的结构化补充分析，与 TradingAgents 的独立模型环境不同。`NEWS_BACKGROUND_ENABLED=false` 可关闭 API 在线期间的增量调度；固定 GitHub Actions 不依赖该后台开关。

### 调度、游标与预算

固定调度按 `America/New_York` 与 XNYS 交易日历执行。交易日有 8 个时点：`06:00`、`07:30`、`08:45`、`09:45`、`11:30`、`14:00`、`16:15`、`20:00`；非交易日只执行 `non-trading-12:00`。每天 12:00 的 Actions cron 在交易日会被日历校验记录为跳过，不会伪造一次成功快照。Actions 可能排队或漏跑，因此这里是研究自动化，不是实时告警 SLA。

API 在线且后台调度开启时，增量间隔为：SEC 15 分钟、GDELT/Yahoo 45 分钟、Finnhub 60 分钟、Marketaux 120 分钟、Federal Reserve 30 分钟、openFDA 24 小时；Alpaca News 在权限允许时使用流式接收并以游标补齐。Alpha Vantage 只参加固定批次。每次采集都从最后成功证据继续，不重扫已经确认的时间窗。

应用内部还执行比免费层上限更保守的请求预算：Alpaca 20/轮、SEC 8/秒、Finnhub 20/轮、Marketaux 64/日、Alpha Vantage 8/日、GDELT 4/轮、Yahoo 10/轮、Federal Reserve 12/轮、openFDA 4/轮。这些是 Northstar 的保护上限，不是供应商额度承诺；供应商条款或套餐变更后必须重新核对。网页“手动刷新”和 CLI 复用同一游标、日预算、限流和熔断状态，不能绕过额度。

本地手动运行示例：

```bash
backend/.venv/bin/python -m us_stock_quant.cli refresh-news \
  --mode demo --phase fixed --slot 06:00

backend/.venv/bin/python -m us_stock_quant.cli refresh-news \
  --mode live --phase incremental
```

`GET /api/v1/news/status?mode=demo|live` 查看快照、覆盖、来源和下次时点；`GET /api/v1/news/runs` 查看运行历史。页面中的“全部事件”为完整时间线，“需要关注”只显示较高重要性或低置信度事件，因此离线演示首次进入该筛选时可能是有效的零结果。

### 状态判读

- `succeeded`：所选来源完成；事件数可以为 0。
- `partial`：部分来源失败，或所选来源都失败但旧事件缓存仍可用；必须同时看最近成功时间和陈旧程度。
- `failed`：没有任何成功来源且没有可接受的事件缓存。
- `skipped`：固定时点与交易日历不匹配；不会推进游标。
- “已检查 N/M”说明 N 只股票已有本轮覆盖证据。`N=M` 且事件为 0 是可信零结果；`N<M` 才是覆盖未完成。
- “未配置”“不可用”和“检查中”是不同状态；存在旧事件不等于当前来源健康。

### GitHub Actions 状态与恢复

`.github/workflows/news-refresh.yml` 会尝试恢复最近一次成功运行的脱敏状态，导入后执行固定或增量刷新，再导出公开状态。`northstar-news-state-*` 与安全运行报告的保留期均为 30 天。公开状态删除私人持仓标记，不包含密钥、环境变量或完整文章；它仅供后续 Actions 延续游标与公开事件历史，不会自动下载到本机或同步到 iPhone。

恢复顺序：

1. **单源/部分来源失败**：不要删库或重置游标；保留旧事件，等待 `retry_after`/熔断恢复后再手动刷新。
2. **artifact 过期或不存在**：恢复脚本会跳过过期产物。Actions 的 `--bootstrap-live-universe` 会重新生成 live 数据快照与筛股股票池再开始新的新闻历史；已过期且无备份的历史不会被伪造或自动找回。
3. **Alpaca 凭据存在但新闻不可用**：这通常是 Market Data News entitlement 或套餐边界，不是“已配置”等于“可用”。保留其他来源，核对 Alpaca 账户权限；不要把 IEX 行情权限当成 News 权限。
4. **AI 返回格式错误**：事件照常显示，AI 状态记录安全的 `invalid_ai_response`。同一事件版本、提示版本和模型标识的失败记录不会被覆盖；修正端点后由新事件版本、模型标识或提示版本产生新分析，当前没有就地覆盖重试入口。不要跳过结构校验。
5. **首次 live 股票池不存在**：本地先执行 `make live`；Actions 使用受控的 `--bootstrap-live-universe`。若基础日线刷新失败，新闻任务应失败而不是用空股票池声称完成。

新闻中心不写量化因子、筛股排名、目标仓位、信号或订单。恢复新闻状态时也只允许新闻表和新闻游标变化。

## TradingAgents 独立环境

“AI 投研”调用固定在 `third_party/tradingagents` 的 TradingAgents 0.3.1。它的 LangChain、LangGraph 和各模型 SDK 不会安装到 Northstar 主后端环境；首次使用时在项目根目录创建独立环境：

```bash
python3.12 -m venv third_party/tradingagents/.venv
third_party/tradingagents/.venv/bin/python -m pip install -e third_party/tradingagents
```

如果使用其他解释器，在本地 `.env` 或启动 API 的 shell 中设置其绝对路径：

```bash
TRADINGAGENTS_PYTHON=/absolute/path/to/python
```

模型供应商、模型、API 地址和 API key 使用 TradingAgents 原生变量，例如 `TRADINGAGENTS_LLM_PROVIDER`、`TRADINGAGENTS_DEEP_THINK_LLM`、`TRADINGAGENTS_QUICK_THINK_LLM` 和供应商自己的 `OPENAI_API_KEY` 等。只把真实值写入已被 Git 忽略的 `.env`，不要使用前端 `VITE_*` 变量。Northstar 不校验模型余额或 key；它只检查固定源码、独立解释器和 `import tradingagents` 是否真实可用。

启动 API 后检查状态：

```bash
curl -s http://127.0.0.1:8000/api/v1/ai-research/status
```

`source_installed=true` 表示固定源码完整；`environment_ready=true` 只表示引擎可以导入，不表示模型 key、模型余额、网络和所有外部数据源必然可用。网页顶部“AI 投研”会显示相同状态。一次完整分析会调用多名智能体和外部数据工具，耗时和模型费用明显高于普通问答，建议先使用 1 轮深度。

运行结果写入 `runtime/tradingagents/runs/`，不会进入量化信号、目标权重或真实订单。若任务失败，先在启动 API 的终端检查 TradingAgents 原生错误，再核对本机 `.env`；不要把包含凭据的错误日志上传到仓库。

## CLI

```bash
backend/.venv/bin/python -m us_stock_quant.cli --help
backend/.venv/bin/python -m us_stock_quant.cli seed-demo
backend/.venv/bin/python -m us_stock_quant.cli refresh-live --years 10
backend/.venv/bin/python -m us_stock_quant.cli screen --mode demo
backend/.venv/bin/python -m us_stock_quant.cli backtest --mode demo
```

所有命令默认写入项目 `runtime/`。可在子命令之前增加 `--runtime /absolute/path` 使用独立目录。

## 验证与故障恢复

```bash
make verify        # Python/React 单元测试、lint、类型检查、生产构建
make e2e           # 启动本地服务，运行桌面和 iPhone Chromium 流程
make smoke         # 对已启动的 API 和网页做快速探活
node scripts/verify-no-secret.mjs
npm --prefix frontend audit
```

### 限流、断线和来源异常

- 429 或信用预算耗尽：不要删除 `runtime/`，也不要立即高频重试。等待供应商分钟/日窗口恢复后再运行 `make live`；上一份已提升快照和最后有效报价仍可读。
- Alpaca/Finnhub 断线：两条流分别按 1/2/4/8/16/30 秒上限退避重连，单源失败不会停止另一源。Massive 正式核验按 5 次请求/分钟串行运行，不参加 15 秒盘中轮询；Twelve Data 仅用于可选补充。没有合格盘中报价时，网页使用带快照交易日和来源标识的正式日线参考价，不显示空价格或把旧值伪装成实时。
- SEC 403/429：检查 User-Agent 是否包含真实联系邮箱，停止并发抓取，等待访问恢复。SEC 官方总上限是每秒 10 次，本项目节奏更保守。
- schema_changed：停止把新响应提升为有效快照，查看 `GET /api/v1/providers/status` 后升级映射与测试；不要靠跳过校验强行写库。
- 新闻来源的 `schema_changed` 或单条异常数据：原响应不会直接进入可见事件，安全字段进入隔离记录；其余来源继续，运行按真实结果标记 `partial` 或 `failed`。

免费行情刷新失败时，网页保留上一份有效 LIVE 快照和最后有效报价，不会自动切换到演示数据，也不会让半成品覆盖成功快照。若端口占用，先检查 8000 和 5173 的既有进程。运行数据可整体备份 `runtime/`，其中 SQLite 保存元数据和最新报价，`snapshots/` 保存 Parquet 和校验清单。

## 真实供应商冒烟测试与使用边界

只有在本地 `.env` 已配置 Alpaca、Massive 与 SEC，并明确接受向八个官方来源发送 AAPL、SPY、INTC 代码或公开日期范围后，才运行完整流程：

```bash
backend/.venv/bin/python -m us_stock_quant.cli db-upgrade
NORTHSTAR_LIVE_SMOKE=1 backend/.venv/bin/python -m pytest \
  backend/tests/integration/test_official_provider_smoke.py -m integration -q
backend/.venv/bin/python -m us_stock_quant.cli operations run-due
backend/.venv/bin/python scripts/verify-live-data-authority.py --runtime runtime
```

冒烟测试强制检查 Alpaca SIP 十年股票日线、Massive 最近两年核验日线、Alpaca 公司行动、Nasdaq Trader、SEC Company Facts、Wikimedia 点时成员和 U.S. Treasury 利率，且不打印凭据。Massive 客户端按免费层节流；HTTP 429、权限不足、返回结构变化和任一正式来源缺失都不能被记作全量成功。可选 Twelve Data 拆股核验被限流时只保留待处理候选，不得伪装为已验证。未设置 `NORTHSTAR_LIVE_SMOKE=1` 时测试会跳过，跳过绝不算真实验收通过。

标准输出始终只有固定的脱敏 JSON，不含错误堆栈、请求 URL、原文或凭据。退出码 `0` 才表示活动 LIVE 快照的两类 v2 authority、严格八源集合、条款哈希、底层原始/衍生 receipt、最新 XNYS session、Alpaca raw/all 双视图、Alpaca/Massive 同窗口 OHLCV 重算核验、双源公司行动原始页、Massive 两年范围和当前决策股票范围、SEC 点时边界、Wikimedia 历史成员价格覆盖、Treasury 数据和 SPY RV20 重算同时通过；`2` 是证据/授权尚未完整，`3` 是校验值或点时完整性失败，`4` 是运行库不可读。CI fixture 不能替代本机真实 runtime 验收。

### v1 旧 artifact 说明

既有 v1 快照可能引用 `massive_bars`、`massive_corporate_actions`、`cboe_indices`、`federal_reserve_fred` 或 `sp500_reference`。旧 artifact 不会仅凭 provider 名称被新 v2 协调器计入正式来源；只有新请求范围、原始收据、许可和 manifest 全部绑定后，`massive_bars` 才能成为 v2 次证据。不要删除旧 artifact；新快照成功后仍保留它们用于审计。

官方供应商测试被跳过不算通过，部分 manifest 不算正式数据成功，本机验收报告不得提交到 Git。外部订阅权限失败必须保留安全的 provider/dataset 原因码；不能通过切换 Demo、IEX、Yahoo 或删除检查把命令改成退出 `0`。

当前配置用于个人研究原型，不构成投资建议，也不授予向客户展示或再分发数据的权利。进入私募、投顾或商业 SaaS 阶段前，应另行采购全市场 SIP、点时基本面、公司行动和退市数据，确认展示/缓存/再分发授权，并建立独立的下单、盘前盘后、熔断、审计和人工复核机制。

新闻同样保留 provider、原媒体署名、原文链接和短摘录；默认不保存完整付费文章。抓取许可、摘录长度、缓存期限、客户端展示和再分发权必须逐来源核对。进入私募、投顾、客户报告或商业产品阶段时，即使免费个人研究仍能访问，也必须重新进行许可证、专业使用、数据出境、投资建议与人工复核审查。
