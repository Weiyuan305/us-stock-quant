# TradingAgents AI 投研接入设计

## 1. 目标

在 Northstar 顶部导航新增“AI 投研”，让用户从网页提交一只美股的 TradingAgents 分析，并查看原生多智能体报告。第一阶段把 TradingAgents 作为独立第三方研究引擎接入，不改变 Northstar 的筛股、因子、组合权重、风险判断或交易逻辑。

## 2. 第三方源码边界

- 上游仓库：`https://github.com/TauricResearch/TradingAgents`
- 固定版本：`v0.3.1`，提交 `a33fd4c0f134485a43553a2c23a63cb14adbd88f`
- 许可证：Apache-2.0
- 存放位置：`third_party/tradingagents`
- 导入时移除上游 `.git` 元数据，除此之外保持源码内容不变。
- Northstar 的适配器、任务接口、结果存储和网页 UI 全部放在 `backend` 与 `frontend` 自己的目录，不修改第三方 Python 包。

根仓库当前通过 `us-stock-quant` 子目录导出独立 GitHub 仓库，并且主工作区存在尚未提交的 A 股迁移变更。因此本轮不使用会写入根 `.gitmodules` 的 Git submodule，也不在脏工作区直接执行 `git subtree add`；改为导入固定上游快照，并在 `third_party/tradingagents/UPSTREAM.md` 记录来源和更新方法。

## 3. 运行架构

TradingAgents 使用独立 Python 环境，默认解释器为：

```text
third_party/tradingagents/.venv/bin/python
```

可通过 `TRADINGAGENTS_PYTHON` 覆盖。Northstar 后端不直接导入 TradingAgents，也不把其 LangChain、LangGraph 和模型 SDK 依赖装入主后端环境。

一次分析的调用链为：

```text
AI 投研页面
  -> POST /api/v1/ai-research/runs
  -> Northstar RunManager 后台任务
  -> 独立 Python 子进程执行 backend/scripts/tradingagents_bridge.py
  -> TradingAgentsGraph.propagate(ticker, date)
  -> TradingAgentsGraph.save_reports(...)
  -> runtime/tradingagents/runs/<result_id>/result.json
  -> GET /api/v1/ai-research/results/<result_id>
```

桥接脚本只做四件事：加载上游包、把网页参数映射到原生配置、运行原生图、白名单提取报告字段。最终结果保留市场、情绪、新闻、基本面、多空研究、交易计划、风险辩论与组合经理结论，并附上上游生成的完整 Markdown 报告。

## 4. 模型与密钥

Northstar 不增加模型配置页，也不读取、返回或记录模型密钥。子进程继承启动后端时的环境变量，并以 `us-stock-quant` 为工作目录，因此 TradingAgents 继续使用其原生 `.env` 发现与 `TRADINGAGENTS_*` 配置覆盖机制。

网页只提交：

- 股票代码
- 分析日期
- 研究深度（1 至 3 轮）
- 分析师选择（技术/市场、情绪、新闻、基本面）

模型供应商、模型名称、API 地址、API key、数据供应商等均由用户在本机环境中配置，不进入请求体或结果文件。

## 5. 后端接口

### `GET /api/v1/ai-research/status`

返回：

- `source_installed`：固定源码是否存在。
- `environment_ready`：独立解释器是否存在并能导入 `tradingagents`。
- `upstream_version` 与 `upstream_commit`。
- `message`：真实、无歧义的可用状态或具体安装提示。

状态检查不验证模型 key，也不发起模型或行情请求，因此“环境可用”只表示引擎可启动。

### `POST /api/v1/ai-research/runs`

校验股票代码、日期、研究深度与至少一个分析师。环境不可用时返回明确的 `409 ai_research_unavailable`，可用时返回现有 `RunAccepted` 契约。

### `GET /api/v1/ai-research/results/{result_id}`

只读取运行目录中的 `result.json`。路径由服务端生成，路由参数不得直接拼接文件路径。不存在时返回 `404`。

## 6. 失败与安全边界

- 子进程采用参数数组，不通过 shell 拼接用户输入。
- 股票代码只接受大写字母、数字、点和连字符，最长 16 个字符。
- 分析日期不得晚于本机日期。
- 运行最长 30 分钟，超时后任务失败并给出可读错误。
- stdout/stderr 只在失败时提取末尾安全摘要，不在网页显示环境变量。
- 报告是 AI 辅助研究，不自动写入 Northstar 信号、不改变持仓、不生成真实订单。
- TradingAgents 输出具有非确定性；页面必须明确显示“研究参考，不是交易指令”。

## 7. 页面结构

顶部导航增加第五项“AI 投研”，路由为 `/ai-research`。页面优先级为：

1. 引擎真实状态和研究边界。
2. 个股、日期、深度、分析师选择和“开始分析”。
3. 任务进度与失败原因。
4. 最终组合经理结论。
5. 可展开的原生分团队报告。

移动端沿用现有底部导航，五等分展示；表单在 390px 宽度下单列排列，所有按钮与选择控件至少 44px 高，不产生横向滚动。

## 8. 本轮不做

- 不实现模型 API 配置 UI。
- 不复制 TradingAgents 终端 Rich UI 到浏览器。
- 不把 AI 结论混入 Northstar 量化评分、因子回测和组合优化。
- 不自动交易、不接券商、不做多股票批量分析。
- 不修改 TradingAgents 上游源码。

## 9. 验收标准

- `third_party/tradingagents` 与记录的上游提交一致，核心源码无本地修改。
- 独立环境未安装时，页面准确显示不可运行和安装方法；安装后准确显示可启动。
- 使用测试替身可以从 POST 创建任务、轮询成功并读取完整结构化结果。
- 用户的模型密钥不出现在 API 请求、响应、数据库、前端 bundle 或 Git diff 中。
- 前后端全量测试、类型检查、构建与桌面/移动浏览器验证通过。
