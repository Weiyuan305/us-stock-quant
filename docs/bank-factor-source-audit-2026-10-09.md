# 银行因子原始来源与阻断审计（2026-10-09）

本记录是本机冻结快照和公开原始来源的诊断，不是新因子、回测收益、Judge 合格结果或当日交易建议。快照仍为 `live-2026-09-04-5e2e36fe59`，校验和 `cbb1383a23f44a3973c8095425d9e7c3849dcd957600216a6f18db7f1ece6416`。

## 本轮已核验

- 金融板块历史暴露 18,615 行，按对应时间的 Wikimedia 修订、原文哈希、代码、CIK 与子行业交叉验证后 18,614 行匹配；1 行 WRB 缺同一时间的权威 CIK。历史银行组 20 个代码、4,282 个分类暴露点，分类校验和 `f996a4c1dc0de3c1529ad7b185d98032abdb91d48ce704409fa123e510311259`。旧代码缺匹配时只允许同一修订中唯一的相同 CIK 映射，不能凭今天的代码名称补猜。
- 20 个银行代码中，18 个走 SEC Companyfacts。2026-10-09 的原始证据收据 `sec-evidence/0c43be13d2edb2f193cc58680da3faf004c74f228adaf4e4992e6f50dcde143c` 含 22,837 条映射事实，18 个来源请求无缺口；这不等于所有日期、GAAP 标签、申报原文和股价都覆盖。
- FRC、SBNY 不再错误地反复请求返回 404 的 SEC Companyfacts。按 FDIC 官方失败银行名单，FRC 对应 First Republic Bank（旧金山，证书 59017），SBNY 对应纽约 Signature Bank（证书 57053）；伊利诺伊州另有同名 Signature Bank（证书 58264），不能混淆。[FDIC 失败银行名单](https://www.fdic.gov/bank-failures/failed-bank-list)
- FDIC BankFind 官方 API 的只读身份检查：FRC 有 51 个季度（2010-09-30 至 2023-03-31），SBNY 有 87 个季度（2001-06-30 至 2022-12-31），各期的证书号、名称、城市和州与预期一致。[FDIC BankFind API 文档](https://api.fdic.gov/banks/docs)
- 用户在本机亲自确认 FDIC 条款后，独立授权有效期至 2027-10-09；原始季报已实际归档并在落盘后重验。FRC 收据 `fdic-evidence/9ebe6a4dc681754ec31b25d5b16b4b8673e9ee615cc26e8d4c1b7cba999864d2`，SBNY 收据 `fdic-evidence/79af473c357f350b2f3041898c5ca5b4cd4c1bb809ade268023e5c1b1938fcba`。收据绑定本次条款哈希、原始字节、各期身份与报告日期，同时显式标记尚无首次公开时间、非点时合格、非发行人等价。
- 冻结快照原有价格行中，41,680 行可据本行 CIK 和历史金融板块身份验证，4,229 行缺本行 CIK，不能用同一代码的其他日期回填身份。STI 在该快照没有经证明的历史价格；当前同名代码不可当作已退市 SunTrust 股票。

## 未解除的正式阻断

1. FDIC BankFind 的 `REPDTE` 是季度报告期，不是首次公开时间。用户现已配置 FFIEC 并验证通过，本轮真实下载与归档也成功；账户/网络不再是该接口的阻断。未解除的是历史版本与时间语义：PWS 的提交字符串未声明时区，公开 facsimile 接口无 as-of/修订选择参数。不能把当前修订值与早期时间拼接回测。FDIC 原始证券年报已完成两家 2015–2022 年度主表自动解析和独立金额校验，详情见本文末尾；历史公开时间与版本准入仍未完成。[FFIEC PWS 说明](https://cdr.ffiec.gov/public/PWS/PWSPage.aspx)、[FFIEC 接口规范](https://cdr.ffiec.gov/public/Files/SIS611_-_Retrieve_Public_Data_via_Web_Service.pdf)
2. 上轮该机器访问 Wikimedia 官方历史修订端点超时；本轮银行来源验收未重跑该发布步骤。旧的冻结快照及其缓存可供诊断，不冒充当前日更新。
3. STI 的历史股价缺经证明的上市公司身份。不能用现价、同代码不同公司、模拟价格或未经许可的第三方数据补齐。
4. 仍未构造新版本的逐期因子面板、预注册试验、固定 Judge、留出回测和策略晋级。旧十因子批次维持 0 通过、6 统计拒绝、4 数据阻断。今日决策的 `RESEARCH ONLY` 与参考基线是现状，不得写成已解除。

代码新增 `fdic_bankfind_evidence_v2` 独立原始归档和 `fdic_archive_v2` 两次授权检查；归档收据显式标记银行级而非上市发行人级、无首次公开时间、非点时合格，且包含原始字节哈希、身份和条款校验和。未授权时真实 CLI 返回 `blocked_authority`，不触网或落盘；授权完成后真实回填成功。此更改没有调整任何旧因子公式、Judge 阈值或回测结论。

网页「更多」现在有直达 FDIC 卡片的入口。真实浏览器访问 `/more#fdic-bankfind` 时卡片滚动到顶端，确认状态和 2027-10-09 到期日可见、控制台无错误。相关后端 51 项、前端 334 项测试、前端类型检查与生产构建通过；再次运行旧十因子独立验证仍为 0 合格、6 拒绝、4 阻断（`insufficient_qualified_families`）。未运行全仓后端测试或 GitHub CI，本轮未打 macOS 安装包。

## FFIEC 配置成功后的真实续验

用户配置、钥匙串令牌和成功连接结果已在真实 runtime 核对；令牌/用户名未打印、未写入证据收据。请求仅向官方 `ffieccdr.azure-api.us` 发送，单个客户端请求间隔不小于 1.5 秒，响应限制 8 MiB，凭据不随重定向发送。

已归档 2021-12-31 至 2022-12-31 连续五个季度，每季度 FRC/SBNY 各一份，共 10 份、17,127 个 XBRL 字段（含身份与非数值字段，不等于 17,127 条已合格财务事实）。每份保留当期 reporter panel、提交时间原始 JSON、base64 facsimile 原始 JSON、解码 XBRL 和严格 manifest；落盘后用独立读取路径重建身份、季度和哈希。两家 RSSD 分别为 4114567、2942690，证书/名称/城市/州与 FDIC 来源一致。

| 季度 | FRC 收据（`ffiec-evidence/`） | SBNY 收据（`ffiec-evidence/`） |
| --- | --- | --- |
| 2021-12-31 | `c023a10be47b089a3fa0c226def933e6d9f5b0189a14d2319cc359d07a53465b` | `3f2cf8243cc33ed02898569c54bbac4073e0c5db7c12fc623b5902d3d87b2514` |
| 2022-03-31 | `4f42ebc3d96135257ed5253f7134d85554f58d9bc6ee965b93bff91279d36807` | `1b2e00a4cdaed7eb059f0f5b05844dbb88bed0dc20ed681c0ccd79d2a817908f` |
| 2022-06-30 | `8d618c21319e0f1a44cadb10d1e6333cb2c3c8c9ba8cdd063fb5b8c5b06718ff` | `54481e62487d003284ae7ca86099809bdcfa664fc3c43dba3468cc4b7b38a8c4` |
| 2022-09-30 | `5a9a3da5b43c7db286a1988fd4f6afd2943b7689e0ff576059590201b1ece0fe` | `f6828e9af0d8e712adbce3a88ffaaf2ace15cbb87038d31396e3597846298610` |
| 2022-12-31 | `cc26f57e2793af6f381eb186d594f379c6588123f9e010e46151976292e5411c` | `6f4571c3aeab431c14f491c89847bd9d8b4511b59063ff8d988739a3cd041810` |

对 10 份报告逐一检查资产字段和单位：FRC 为 `RCFD2170`，SBNY 为 `RCON2170`，XBRL 单位 USD；对应 BankFind `ASSET` 为千美元，乘以 1000 后十期全部精确相等。这验证了当前两源资产数据的对应关系，不证明原始历史可用性，不能代表其余科目已自动对账。

2022 年末的 PWS 提交原文分别为 `2/27/2023 5:33:51 PM` 和 `2/28/2023 1:12:02 PM`。原文保留，不添加 UTC/美东假设。FFIEC 官方说明当前和历史期间数据都可能更新以反映最新值；本轮没有猜出或伪造“首次发布时区/修订序列”。[FFIEC CDR 说明](https://www.ffiec.gov/node/31)、[公开数据更新说明](https://www.cdr.ffiec.gov/Public/HelpFiles/WelcomeAdditionalInfo.htm)

## FDIC 原始证券年报：新找到并实际归档的补齐路径

官方新站 `securitiesfilings.fdicconnect.fdic.gov` 可按证书检索原始证券报告；公开客户端使用 `/api/instflng/cert/{cert}`、`/api/instflng/{filing_id}` 和附件下载端点。未绕过登录、权限、验证码或访问限制。FRC 证书检索返回 484 条各类申报，原始 2022 10-K 为 filing 11265；SBNY 对应 filing 11266。[FDIC 原始证券申报说明](https://securitiesfilings.fdicconnect.fdic.gov/)

- FRC：收据 `fdic-securities-evidence/b0d19685372f7a498134370baf89efe1254837544b368cf5033ab1c03e799aec`；原件 PDF 1,443,000 字节，SHA-256 `ca61b416c617a15afc2ae3898d4d28fbfede44f5a88698b838dd01b08a704bc9`；attachment 1、原件标记 `O`、公开下载标记 `N`。创建时间 `2023-03-01T03:21:13Z`，最后动作时间 `2023-03-01T03:23:22Z`（原始元数据也保留 `-05:00` 偏移）。[FRC 官方详情](https://securitiesfilings.fdicconnect.fdic.gov/other-filings/detail/11265)
- SBNY：收据 `fdic-securities-evidence/b0109d0417de15693cd11a75395e98b3a7931617e1374fa719bd97a2e9b8e155`；原件 PDF 3,248,996 字节，SHA-256 `872d501df7c192c9613316ee7b5bb40293be0a7a98c882315c4ceab40212ceca`；attachment 1、原件标记 `O`、公开下载标记 `N`。创建时间 `2023-03-01T23:34:59Z`，最后动作时间 `2023-03-01T23:35:25Z`。[SBNY 官方详情](https://securitiesfilings.fdicconnect.fdic.gov/other-filings/detail/11266)

原件 PDF 与完整 API 元数据已实际落盘并重新读取校验；它们不是 PWS Call Report，也不能套用 PWS 的早期提交时间。网页的附件显示日期与申报日不一致，在 FRC 这里可由 UTC/美东转换解释，不能据此声称晚一天申报。FDIC 首页另有公开展示时间窗口说明，仍需在自动化适配中区分附件创建、最后动作、表单申报、公开发布和日频信号可用时间。

PDF 原文检查使用成熟的 pypdf/Poppler，不用 LLM 猜数值。封面确认两份均为 2022 年度报告；完整渲染并肉眼核对 FRC 第 131 页、SBNY 第 121 页的主资产负债表（不是附注的局部资产表）。FRC 的表以百万美元展示，资产 212,639 百万美元，与 Call Report 的 212,638,872,000 美元在披露舍入精度内相容，但不是“精确原值相等”。SBNY 主表以千美元展示，资产 110,363,651 千美元，Call Report 为 110,363,650 千美元，差 1 千美元；原因尚未证实，不能私自改值、套任意容差称精确对账或用一份报告的时间替换另一份。[FRC 官方原件](https://securitiesfilings.fdicconnect.fdic.gov/api/instflng/11265/attachment/1)、[SBNY 官方原件](https://securitiesfilings.fdicconnect.fdic.gov/api/instflng/11266/attachment/1)

因此收据保持 `report_period_verified=false`、`point_in_time_qualified=false`：这是自动化因子适配尚未验收的状态，不否认上述人工样本核对，也不把人工看过两页冒充全历史逐期解析通过。后续工程需补原件逐期解析、科目/单位/披露精度、版本生效与银行发行人映射，再构造版本化金融因子面板并进入固定 Judge。普通工业企业现金流公式不会给银行缺失项填零。

## 原始来源归档阶段验收边界

- 相关后端 92 项测试通过（4 条现有 NumPy/exchange-calendars 弃用警告），Ruff 和 `git diff --check` 通过；覆盖原始格式、身份/季度、缺失或歧义时间、超大响应、请求间隔、原件/保密/修订标记、授权撤回/变更、密钥不归档、篡改、符号链接和幂等性。自审新增先失败后通过的反例：重复 JSON 字段、浮点数冒充整数身份、数字 `0` 冒充布尔 `false`；两条归档路径均已修复，最终代码再次独立读取并验证上述 12 份真实收据。
- 真实网页服务 `/api/v1/health`、`/settings/providers` 和 FFIEC 配置读取均返回 200，FFIEC 启用且钥匙串令牌存在；本轮没有修改前端组件，沿用此前前端测试证据，没有声称重跑全仓或 GitHub CI。
- 真实 API 最新批次为 `824e1e03d339d2c975406770400c1e119efbd8103c6ec070410bbb66f3fc61d4`，context `context-2b8bb36c330c53f82e1592b9`，仍为 0 合格、6 拒绝、4 数据阻断、0 运行失败。本轮只读核对，未重跑旧试验、未修改历史、未触发策略晋级。
- 本轮完成的是已配置来源的真实取数、耐久归档和原件样本审计；不是全链路因子/回测验收完成。未调用收费模型，未提交/推送代码，未打 macOS 包。

## 继续补齐：两家完整年度主表（同日续验）

已新增原件主表解析、官方年度索引回填、独立重读与可用时间准入模块。正式依赖为 pypdf 6.20.0 和纯 Python/MIT 的 pdfminer.six 20260107；旧版 PDF 的 Form XObject、末尾绘制的表头日期、页面外的重复文字层由成熟库的布局坐标处理，不重新实现 PDF 格式，也不放宽金融校验。[pdfminer.six 官方说明](https://pypi.org/project/pdfminer.six/)

真实运行年度窗口 2015–2022，原始官方候选共 19 份（含两份 2014 年报告和一份 API 错标的季报）。最终 v2.3 年度摘要收据：`fdic-annual-history-v2/ca8d236c676cd585b4667dc0de5da70cefea2b1adb451ab65d8a5376206fb126`。该收据完整保存两份官方索引原文、每份原件收据、每条金额及解析版本；落盘后重新加载全部原件并完整重跑解析。中间 v2.1/v2.2 摘要保留为独立研究产物，不覆盖或冒充最终解析版本。

| 银行 | 窗口内年度报告 | 主表财务记录 | 缺失/重复年度 |
| --- | --- | --- | --- |
| FRC | 2015–2022 共 8 份 | 96 条 | 0 / 0 |
| SBNY | 2015–2022 共 8 份 | 81 条 | 0 / 0 |

177 条是包含比较年度的原始披露记录，不是 177 个因子或互不重叠的报告期。科目包括资产、总负债、总股东权益、总净利润，以及明确披露时的普通股归属净利润；未披露普通股科目的旧报告不填零、不把总权益/总利润冒充普通股口径。每条记录保留 USD 精确 Decimal、千/百万单位、披露量化精度、报告期间、PDF 页码、整份原件和页文字校验和。资产=负债+权益只按各金额披露精度的量化区间核验，不套任意比例容差。

发现并保留官方索引异常：FRC filing 8077 的 API 表单为年度 10-K、财年 2022，但实际附件为 2022 年第一季度 10-Q。因此封面与主表是报告期/表单的独立权威，8077 被隔离并写入摘要，未进入任何年度数据。窗口外 FRC filing 1401 不能通过封面/原件解析，也保留失败项；SBNY 索引中的 407 不满足公开原件条件，保留在 `index_blocked_ids`，不影响 2015–2022 年份覆盖。不把索引异常静默删除后宣称全部来源健康。

独立验收没有复用生产解析器：另用 Poppler `pdftotext -layout` 对 16 份报告的 32 页主表重新读取单位、年份列、科目和金额，177 条金额全部精确匹配。额外渲染并人工查看 FRC 2015 资产负债表、FRC 2022 利润表、SBNY 2015 利润表、SBNY 2018 两张主表、SBNY 2022 利润表，确认隐藏的页面外文字未进入可见表头、日期/年份列及千百万单位正确。先前两份 2022 资产负债表的人工核对仍单独保留，不冒充全历史人工逐页看过。

自审额外复现“表头日期缺失但正文附注含 12 月 31 日”的反例，先红后绿修复为只接受正文起始边界之前的单位、日期和年份列。收紧后再次真实回填、落盘及独立重读，16 年度/177 记录覆盖不变，金额与页文字哈希也不变。

### 仍未解除：历史可用时间

新增准入测试保证：无公开证据、未来观察、不同 PDF/元数据版本、手工回填早期时间、无时区时间、篡改金额或资格标记都不能进入历史决策。比较年度数值只从这份原件实际被观察到的时间起可用，不回溯到比较年度。当前可验证证据仅为本次公开原件观察；没有实现接受任意 `verified=true` 或手填日期的后门。

官方附件的创建/最后动作时间及本次保存时间，尚不能独立证明同一 PDF 版本的历史首次公开时间。因此本收据仍为 `publication_evidence=not_established`、`point_in_time_qualified=false`；完整财务金额覆盖不等于历史因子覆盖。下一项所需证据是可核验的同版本历史公开审计/归档，或不晚于对应历史决策的公开可用上界；不需要用户再次配置 FFIEC 令牌。没有该证据时不能替换冻结快照、使用当前修订数值回溯、删掉失败银行来改善收益，或重写旧 Judge 结论。

进一步检查官方公开客户端（当前页面注明 Last Updated 05/21/2026）：说明的是工作日 08:00–22:00 美东时间接收后即时公开、其他时间下一工作日 08:00 公开；这不能自行证明 2015 年某份附件的首次上线时间。客户端也明确支持改变附件的 Public/Confidential 状态，当前 `N` 仅代表目前可公开下载，不证明其历史上始终为公开。读取完整公开元数据和公开客户端路由后，未找到能够绑定原件哈希的历史发布/状态审计；没有调用管理接口或尝试越权。[FDIC 官方公开应用](https://securitiesfilings.fdicconnect.fdic.gov/)、[本次公开客户端](https://securitiesfilings.fdicconnect.fdic.gov/main-ILIBPK63.js)

真实网页/API 续验均为 200；旧批次仍为 `0 qualified / 6 rejected / 4 blocked / 0 failed`。本轮未构造新的合格金融因子面板、未重跑旧试验、未生成通过 Judge 的策略、未解除今日决策的研究限制。未调用收费模型、未改前端、未打 macOS 包、未提交或推送 Git。

最终相关后端回归 193 项通过（4 条既有 NumPy/exchange-calendars 弃用警告）；Ruff、`git diff --check`、依赖一致性检查通过。没有声称执行全仓测试、重跑前端或 GitHub CI。具体实现/验收计划见 `docs/superpowers/plans/2026-10-09-bank-original-financial-history-v2.md`，历史发布证据这一项明确保持未完成。
