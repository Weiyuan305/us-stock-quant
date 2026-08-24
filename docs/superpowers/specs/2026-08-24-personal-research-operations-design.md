# Northstar 本机常驻、权威市场证据与真实研究运营设计

- 日期：2026-08-24
- 状态：产品与技术方向已确认，等待书面规格复核
- 适用项目：`us-stock-quant`
- 运行模式：仅 LIVE；不得回退 DEMO 或合成正式证据

## 1. 背景

Northstar 已具备 LIVE 数据快照、筛选、持仓覆盖层、新闻中心、今日决策、公司统一决策页、因子研究、固定 Judge、组合回测、策略晋级和人工激活等核心能力。当前剩余问题不是继续增加页面或因子名称，而是让这些能力在用户不手工启动命令时也能持续、可恢复地运行，并让影响正式研究结论的数据具备可复核的历史证据。

现有关键边界包括：

- `DailySnapshotCoordinator` 可以分阶段生成 bars、fundamentals、SEC facts、market 和 universe history；
- `LivePublicationService` 已能在同一正式发布事务中更新快照、筛选、今日决策和信号；
- SEC provider 已保留 `accepted` / `filed_at` / `accession` 等点时字段；
- point-in-time 面板和固定 Judge 已具备开发区间、最终 252 个交易日留出集和追加式试验记录；
- 正式回测拒绝伪造 VWAP 和缺少公司行动证据，但生产数据源尚未提供可以解锁这些场景的权威 receipt；
- 当前只有新闻 GitHub Actions 定时刷新，没有覆盖全链路的本机运营调度、运行账本、备份恢复和健康状态。

因此，本设计确认采用：

1. **本机 Mac 常驻**作为个人私有运行环境；
2. **Alpaca SIP** 作为正式 VWAP 历史证据主源；
3. **Massive** 作为市场数据与公司行动的独立双源核验；
4. **SEC filed/accepted/accession facts** 作为质量、价值等四因子的历史点时依据；
5. **本机 launchd + Python due-time orchestrator** 完成自动运行、追赶、监控、通知和备份；
6. 继续禁止券商连接、订单提交和自动交易。

## 2. 目标

一期必须实现：

1. 在 Mac 登录、重启和短时休眠后自动恢复 Northstar 服务；
2. 按纽约交易日和既有业务时点自动完成 LIVE 快照、持仓覆盖、新闻、信号和今日决策刷新；
3. 为正式回测提供可追溯的 Alpaca SIP VWAP receipt，不允许调用者自签 provider 标签；
4. 以 Alpaca 与 Massive 双源建立拆股、现金分红等公司行动的点时证据；
5. 使用 SEC 历史申报时点重建四因子候选，禁止当前基本面回填历史；
6. 将运营步骤、输入输出 checksum、失败原因、重试和最后成功交易日持久化；
7. 提供本机健康状态、固定安全通知、在线 SQLite 备份、校验和恢复演练；
8. 缺少权限、覆盖、历史时点或双源一致性时返回结构化不可用，不显示演示数据，不伪造正式证据；
9. 保留人工研究、人工批准和人工策略激活；自动化不得自行发掘并激活新策略；
10. 对所有正式生产变更执行 TDD、全量回归、前端构建、E2E、密钥扫描和真实本机验收。

## 3. 非目标

一期不实现：

- 云端公开部署、多人账号或远程公网访问；
- 券商 API、订单创建、订单提交或自动交易；
- 盘中高频、分钟级或 tick 级策略；
- 用合成 VWAP、复权收盘价或 provider 名称替代权威 receipt；
- 为缺失的公司行动公告时间推断一个时间戳；
- 用今天的 SEC 基本面填充过去的研究面板；
- 让 Agent 修改固定 Judge、硬风控、最终留出集或激活权；
- 自动生成、自动晋级或自动激活策略候选；
- 伪造 20 个月观察历史、补写不存在的月末信号或未来收益；
- 把包含私人持仓、现金或数据库的运行状态上传到 GitHub Actions artifact。

## 4. 设计原则

### 4.1 产品可用与正式证据分层

产品页面可以在部分可用状态下继续展示最近一次成功的真实数据，但正式研究和晋级必须 fail closed：

- 一般新闻源暂时限流，可以保留旧事件并显示降级；
- SIP 权限不足时，VWAP 场景必须为 `authoritative_vwap_unavailable`；
- 公司行动证据冲突时，相关回测必须为 `corporate_action_evidence_conflict`；
- SEC 点时覆盖不足时，四因子候选只能是 `limited` 或 `blocked`；
- 任何状态都不能回退 DEMO 或悄悄改用另一种数据口径。

### 4.2 最后良好状态不可被失败覆盖

每轮运行先准备候选状态，再完成校验和原子发布。任一步失败时：

- 当前活跃 LIVE 快照、今日决策和策略指针保持不变；
- 本轮记录明确失败步骤与固定安全原因；
- 临时目录、部分 receipt 和未完成数据库事务不得被读取为正式证据；
- 下一轮从持久运行账本判断安全重试或从头重做。

### 4.3 私人数据最小暴露

外部数据请求只允许发送公开股票代码、日期区间和公开市场参数。不得发送：

- 持仓股数；
- 成本价；
- 账户现金；
- 组合 ID 或组合 checksum；
- 今日建议金额或目标权重。

持仓专项新闻、公司行动或市场数据请求可以发送该股票代码，但不能携带任何账户上下文。provider 凭据只存在本机 `.env`，不得进入响应、日志、artifact、备份 manifest 或通知正文。

## 5. 总体架构

```mermaid
flowchart LR
    L["launchd\nApp + Operations Runner"] --> O["OperationsOrchestrator\nXNYS due-time / catch-up / ledger"]
    O --> B["Safe backup"]
    O --> S["LIVE snapshot + holding overlay"]
    O --> N["News due slots + incremental"]
    O --> G["Signal settle/generate + Today"]
    O --> H["Health report + notification"]

    A["Alpaca SIP\nraw daily bars + VWAP receipts"] --> E["Evidence Repository"]
    M["Massive\nsplits/dividends cross-check"] --> E
    C["Alpaca Corporate Actions"] --> E
    SEC["SEC filed/accepted/accession facts"] --> P["Point-in-time four-factor panel"]
    E --> R["Formal PortfolioBacktester"]
    P --> J["Fixed Judge + hidden holdout"]
    J --> V["Versioned candidate + manual activation"]
    R --> V
```

系统仍由一套 Python 3.12 后端、一套数据库 schema 和一套前端组成，不引入第二个 Python 版本或第二套研究运行时。

## 6. 本机常驻与自动运行

### 6.1 服务进程

正式本机运行采用一个 FastAPI 进程：

- 监听 `127.0.0.1`；
- 同时提供 `/api/v1` 和构建后的前端静态资源；
- 不依赖 Vite development server；
- 由 launchd 在登录时启动，并在异常退出后重新启动；
- 运行目录、数据库、artifact 和日志路径均为显式配置，禁止依赖当前 shell 工作目录。

### 6.2 Operations Runner

第二个 launchd job 每 15 分钟调用轻量 CLI，例如：

```text
northstar operations run-due
```

launchd 不硬编码“美东 9:30”或夏令时换算。`run-due` 使用 `America/New_York`、XNYS calendar 和持久运行账本决定当前应执行的步骤。

### 6.3 每日顺序

每个目标 XNYS session 的标准流程固定为：

1. 数据库 schema 与 runtime compatibility 审计；
2. 运行前在线备份；
3. LIVE daily snapshot 准备与发布；
4. 当前默认组合的 holding overlay 同步；
5. 新闻固定槽位和 incremental catch-up；
6. 信号观察结算、当日信号生成和 Today 决策原子发布；
7. 资本参考成熟度与正式策略状态重算；
8. 健康报告、固定安全通知和运行后备份。

同一 session、phase 和输入 checksum 的成功结果只允许一次。睡眠、关机或网络失败后，runner 计算遗漏的 due work 并按顺序追赶，不重复已经提交的步骤。

### 6.4 并发和恢复

- 进程级锁防止两个 runner 同时执行；
- 数据库 CAS/唯一键防止多进程重复提交；
- 每个步骤记录 `queued | running | succeeded | partial | failed | skipped`；
- `running` 记录带 owner、lease 和 fencing token；
- lease 过期后仅允许新的 owner 接管，旧回调的晚到写入被拒绝；
- Agent 研究只允许恢复用户已批准但中断的 run，不自动创建新候选，不自动打开最终留出集，不自动激活策略。

## 7. Alpaca SIP VWAP 主证据

### 7.1 请求合同

正式 VWAP 证据只接受 Alpaca historical stock bars 的显式请求：

```text
feed = sip
timeframe = 1Day
adjustment = raw
symbols = exact requested symbols
start/end = exact evidence interval
```

receipt 保存：

- provider、API version、endpoint identity 和 feed；
- 规范化请求参数 checksum；
- 每页原始响应 bytes checksum、页顺序和 pagination token identity；
- 请求发出和响应接收时间；
- exact ticker/session grid；
- 每行 open/high/low/close/volume/trade_count/VWAP；
- schema version、parser version、内容 checksum 和 availability timestamp。

原始 receipt 与规范化行均为不可变记录。正式 `BarEvidence` 只能由 repository 读取并重新核对这些记录后构造，应用请求或测试回调不能自行声明 `polygon-sip-vwap` 或 `alpaca-sip` 标签来解锁正式场景。

### 7.2 权限探测和降级

启动或首次刷新时，以公开股票和短区间做不回显凭据的 SIP entitlement probe。结果固定为：

- `available`：允许进入正式历史抓取；
- `forbidden`：套餐/权限不支持；
- `rate_limited`：按 provider retry policy 重试；
- `unavailable`：网络、协议或响应不满足合同；
- `invalid_response`：字段、分页、来源或内容不合法。

只有 `available` 可以生成正式 receipt。IEX 或其他 feed 可以作为观察数据，但不得替代 SIP，系统也不得自行用 OHLC 推导 VWAP。

### 7.3 历史补齐

历史抓取按 ticker、日期窗口和页面分片，可中断恢复：

- 先写 owned staging receipt；
- 完整校验 exact grid、分页、大小、数值和 checksum；
- 原子发布并 fsync；
- 再在数据库中提交 receipt identity；
- 相同请求和内容幂等复用；
- 相同 identity、不同内容触发 immutable conflict。

## 8. 公司行动双源证据

### 8.1 来源和字段

主来源为 Alpaca corporate actions，独立核验来源为 Massive splits/dividends。规范化事件至少包含：

- ticker、action type；
- provider event ID；
- declaration、ex、record、payable/execution 日期；
- split from/to 或 ratio；
- dividend cash、currency 和 frequency；
- provider status/quality；
- raw receipt checksum 和 received_at。

### 8.2 匹配规则

双源事件按 ticker、类型、effective/ex date 以及 ratio/cash 进行确定性匹配。匹配结果为：

- `confirmed`：关键经济字段一致；
- `single_source`：仅一源有完整事件；
- `conflict`：日期、ratio、cash 或类型不一致；
- `ambiguous`：一个事件对应多个候选；
- `late`：证据在所需决策时点之后才可见；
- `incomplete`：声明日期、关键字段或分页不完整。

正式回测只使用在对应决策收盘前已经可见、且满足固定 policy 的事件。`conflict`、`ambiguous`、`late` 和 `incomplete` 一律结构化不可用。任何缺失声明时间不得通过推断补齐。

### 8.3 回测处理

- 原始价格、原始成交量和公司行动使用同一 share basis；
- 拆股在 effective session、待执行订单之前处理；
- 现金分红只在点时可见且满足 policy 时入账；
- fractional entitlement、缺失 receipt 或双源冲突整段 fail closed；
- 公司行动 receipt、匹配结果和回测输入 checksum 必须共同绑定正式 scenario。

## 9. SEC 点时四因子

### 9.1 点时事实

每个研究 session 只允许读取 `filed_at <= exact XNYS close` 的 SEC facts。可用时间优先使用 accepted timestamp；没有精确 accepted 时间时采用已有保守规则，不把申报日当天未知时刻视为提前可见。

修订文件仅在修订的 filed/accepted 时点之后替代旧值。facts 按 ticker、taxonomy、tag、unit、period、form、accession 和 filed_at 保留，冲突或同优先级歧义 fail closed。

### 9.2 财务重建

- 收入、净利润、经营现金流和资本支出按不重叠季度构建 TTM；
- 资产、负债和权益使用对应决策时点最新可见的资产负债表期末值；
- 不跨单位、币种或不兼容 fiscal period 混合；
- 缺失保持 `null`，不得使用当前值、行业均值或未来申报填充；
- 保留每个派生值引用的 accession、period、tag 和 filed_at。

### 9.3 候选四因子

第一版复用现有产品定义和权重构建四个点时候选族，不直接修改当前 UI 排名：

1. 质量：ROE、净利率、自由现金流率；
2. 资产负债：debt/equity 与相关稳健性；
3. 价值：earnings yield；
4. 现金价值：FCF yield。

候选先进入版本化 factor registry，再经过：

- point-in-time coverage；
- purged walk-forward 和 embargo；
- 最终 252 个交易日隐藏留出集；
- 多重试验惩罚；
- 五个成交/成本/延迟场景；
- 固定 12 项策略 gate；
- 人工批准和原子激活。

因此，四因子研究不会在创建后立即改变今日决策。只有完整正式证据合格且用户明确激活后，统一公司决策才读取新策略版本。

## 10. 运营账本、状态与通知

### 10.1 数据模型

追加式运营记录至少包含：

- `operations_run_id`、target XNYS session、trigger kind；
- phase、attempt、owner/fence；
- started/completed timestamps 和 duration；
- input/output checksum；
- fixed status、safe code、retryable；
- last successful snapshot/decision/backup identity；
- evidence coverage summary；
- 自然成熟计数，例如独立月末批次和已成熟 20 日结果数量。

错误码只允许固定安全 allowlist，例如：

- `schema_audit_failed`
- `backup_failed`
- `live_refresh_failed`
- `holding_sync_partial`
- `news_refresh_partial`
- `evidence_entitlement_unavailable`
- `evidence_conflict`
- `restore_verification_failed`

原始 exception、URL query、provider payload 和凭据不得进入持久错误或 API。

### 10.2 API 与界面

新增严格只读接口：

```text
GET /api/v1/operations/status
```

返回：

- 应用服务和 runner 状态；
- 当前/最近运行及每一步安全状态；
- 最近完整交易日、下次 due 时间和 catch-up 状态；
- 数据源与正式证据覆盖；
- 最近备份和恢复演练状态；
- 自然观察成熟度；
- 仅固定安全的 limitation 列表。

前端在“更多”或今日决策运营区展示一个简洁状态卡，不用模拟进度条，不将旧成功伪装为当前成功。

### 10.3 通知

macOS 通知仅发送固定摘要，例如“Northstar 今日刷新成功”“SIP 权限不可用”“备份校验失败”。详细信息留在本机状态页。通知不得包含 ticker 持仓关系、股数、现金、API key 或原始错误。

## 11. 备份与恢复

### 11.1 备份

SQLite 使用在线 backup API，不直接复制正在写入的主数据库。备份范围包括：

- SQLite 数据库；
- snapshot store；
- research contexts、factor/strategy/backtest artifacts；
- VWAP 与公司行动 receipt；
- operations ledger 和必要的 runtime manifests。

每个备份在 owned staging 中生成 exact path、byte size 和 SHA-256 manifest，完成校验、file fsync、directory fsync 后原子 rename。保留策略为：

- 14 个日备份；
- 8 个周备份；
- 12 个月备份。

删除只针对 manifest 已确认、位于 exact backup root 的过期备份；不跟随 symlink，不接受 hardlink、special file 或 path traversal。

### 11.2 恢复

恢复 CLI 只允许恢复到新的 runtime directory：

```text
northstar backup verify <backup-id>
northstar backup restore <backup-id> --target <new-runtime-dir>
```

流程：

1. 验证 exact manifest、路径、大小和 checksum；
2. 解包或复制到新的 owned staging；
3. 运行 SQLite integrity check、foreign key check 和 frozen schema audit；
4. 重验 snapshot、receipt 和 artifact 内容地址；
5. 原子发布为新目录；
6. 输出固定安全结果。

恢复不得原地覆盖当前运行目录。上线验收必须在临时目录执行一次真实恢复演练并启动只读健康检查。

## 12. 失败策略

| 场景 | 产品行为 | 正式研究行为 |
|---|---|---|
| Alpaca SIP 无权限 | 显示权限不可用及配置提示 | VWAP 场景 unavailable |
| Massive 限流 | 重试并保留旧真实状态 | 新公司行动证据不晋级 |
| 双源公司行动冲突 | 显示证据冲突 | 相关区间 fail closed |
| SEC 覆盖不足 | 因子显示 limited/null | 不通过 coverage gate |
| 新闻部分来源失败 | 保留旧事件并显示 partial | 新闻相关 gate fail closed |
| LIVE 刷新失败 | 继续展示最后良好快照并标过期 | 不发布新快照/信号/决策 |
| 备份失败 | 当前产品可继续只读 | 后续破坏性操作禁止执行 |
| 通知失败 | 记录 notification_failed | 不影响已成功业务事务 |
| 进程崩溃 | launchd 重启并按账本追赶 | fencing 拒绝旧进程晚写 |

## 13. 自然成熟与真实声明

资本参考所需的 20 个独立月末批次和每批成熟 20 个交易日结果，仍需约 20 个月自然积累。系统可以自动生成、结算、展示进度和在重启后追赶，但不能：

- 从同一月份伪造多批观察；
- 用历史回测输出冒充真实发布后的观察；
- 用未来价格提前结算；
- 修改既有不可变观察；
- 因未成熟而切回 DEMO。

在成熟前，产品可以给出基于正式策略、真实组合、现金和硬风控的人工研究建议，但必须明确资本参考状态，不得声称已经完成 20 个月真实观察，也不得自动执行交易。

## 14. 被否决的替代方案

### 14.1 Massive 单源

实现较简单，但当前 Basic 历史覆盖约两年；满足更长历史需要付费层。单源也无法提供独立公司行动核验，因此不采用。

### 14.2 只从今天开始前向收集

证据最纯，但严格历史 VWAP 场景要积累多年，无法在合理时间内完成已有策略的历史验证。仍保留前向持续收集，但以 Alpaca SIP 合法历史作为首批正式证据。

### 14.3 GitHub Actions 承载全部生产状态

GitHub Actions 适合 CI 和公开数据 smoke，不适合保存私人持仓、现金、SQLite 和长期本地 artifact。正式状态留在本机。

### 14.4 立即部署 Oracle/Vercel/Cloudflare

当前只供本人使用，本机运行更符合隐私、成本和状态一致性要求。未来云部署通过 runtime、storage 和 notification adapter 替换实现，不改变证据协议。

## 15. 安全与资源边界

- 所有 HTTP provider 使用 origin allowlist、禁止危险 redirect、固定 timeout、最大页数、最大 bytes 和严格 JSON schema；
- pagination token、ticker、日期和 provider error 均严格类型化；
- 所有浮点拒绝 NaN/Infinity，所有时间使用 exact aware UTC；
- receipt/artifact 只允许 regular file、`nlink == 1`、exact canonical path；
- 数据库新表为追加式或显式状态机，schema 由 frozen metadata 审计；
- 所有不可变 identity 和 checksum 覆盖请求、来源、时间、数据内容和解析版本；
- 日志、状态 API、通知和 CLI 错误仅输出固定安全信息；
- 任何 provider 调用、artifact 写入、数据库写入和恢复命令都有明确资源上限；
- 项目仍不包含 broker client、order model 或订单提交 side effect。

## 16. 验收标准

### 16.1 离线自动测试

- Alpaca SIP entitlement、bars schema、pagination、重复页、越界 symbol/session、origin/redirect、超时、限流、超限 bytes、NaN/Infinity 和 secret-safe errors；
- Alpaca/Massive 公司行动 exact schema、双源匹配、冲突、歧义、late/incomplete、拆股和分红点时可见性；
- SEC amendment、accession、unit、period、同日时点、TTM 不重叠季度、缺失保持 null 和四因子 checksum；
- runner 的 DST、XNYS holiday、睡眠追赶、exact once、锁、lease、fencing、崩溃恢复和最后良好状态保留；
- 备份的 corruption、symlink、hardlink、path traversal、rename crash、retention 和 SQLite restore/integrity；
- 正式回测对 receipt、公司行动、calendar、point-in-time、成本、容量、checksum 和 typed unavailable 的完整回归；
- 状态 API 和前端严格 decoder，不保留 raw payload、secret 或 extra fields。

### 16.2 工程门禁

- 全 backend tests；
- Ruff check 与本次文件 format check；
- 全 frontend tests、typecheck 和 production build；
- Playwright/E2E；
- secret scanner 和 hostile fixture tests；
- `git diff --check`；
- GitHub Required CI 全绿。

### 16.3 真实本机验收

在不输出凭据的前提下，经用户明确授权后：

1. 使用 AAPL/SPY 等公开 symbol 探测 Alpaca SIP entitlement；
2. 拉取短区间 SIP daily bars 并验证 receipt 与 VWAP；
3. 拉取一组已知拆股/分红事件并完成 Alpaca/Massive 双源核验；
4. 对一个历史 session 重建 SEC 点时四因子并核对 accession/filed_at；
5. 安装 launchd jobs，模拟 sleep/catch-up 和重复触发；
6. 执行一次 LIVE due run，确认旧良好状态不会被失败覆盖；
7. 创建在线备份并恢复到临时目录，执行完整性和只读健康检查；
8. 浏览器验收运营状态、今日决策和公司页无回归；
9. 确认没有 broker/order/network execution path。

如果账户实际没有 SIP 权限，验收结果必须如实记录为 `authoritative_vwap_unavailable`，并给出套餐/配置说明；不能将该项报告为已完成。

## 17. 实施分解

书面规格确认后，实施计划按以下独立可验收阶段展开：

1. 冻结 receipt、公司行动、运营账本和备份 manifest 的领域合同与 schema；
2. Alpaca SIP provider、entitlement probe 和 receipt store；
3. Alpaca/Massive 公司行动双源仓库与匹配器；
4. 将权威 receipt 接入研究 context exporter 和正式 backtest evidence repository；
5. SEC 点时四因子候选生成与固定 Judge 集成；
6. operations orchestrator、ledger、CLI 和 launchd；
7. 在线备份、恢复、保留策略和恢复演练；
8. operations status API、前端状态卡和生产静态前端服务；
9. 全链路真实验收、CI、运维文档和 PR。

每个阶段必须先写失败测试，观察 RED，再做最小 GREEN；不得以扩大 scope、放宽校验、插入 DEMO 数据或跳过正式 gate 的方式通过测试。

## 18. 参考资料

- Alpaca About Market Data API: <https://docs.alpaca.markets/us/docs/about-market-data-api>
- Alpaca Historical Data: <https://docs.alpaca.markets/us/docs/historical-stock-data-1>
- Alpaca Market Data FAQ: <https://docs.alpaca.markets/us/docs/market-data-faq>
- Alpaca Corporate Actions API: <https://docs.alpaca.markets/us/reference/corporateactions-1>
- Massive Splits API: <https://massive.com/docs/rest/stocks/corporate-actions/splits>
- Massive Dividends API: <https://massive.com/docs/rest/stocks/corporate-actions/dividends>
