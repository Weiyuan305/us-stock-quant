# 本地运行与维护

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

访问 `http://127.0.0.1:5173`。默认演示数据无需网络。网页右上角切换到“免费行情”时，会运行多来源日线刷新并在完成后自动生成筛选。

## 免费数据源配置

1. 在 [Alpaca](https://app.alpaca.markets/signup) 注册账号并创建 Market Data API key。Basic 免费行情只覆盖 IEX，当前实现最多订阅 30 个股票；把 key 写入本地 `.env` 的 `ALPACA_API_KEY` 与 `ALPACA_SECRET_KEY`。
2. 在 [Twelve Data](https://twelvedata.com/register) 注册 Basic key，写入 `TWELVE_DATA_API_KEY`。客户端预算为每分钟 8、每日 800 credits，主要用于收盘价交叉验证和断线备用，不作为全宇宙高频轮询器。
3. SEC 无需 API key，但自动访问必须可识别。在 `SEC_USER_AGENT` 填写 `Northstar your-email@example.com` 一类的“应用名 联系邮箱”，不要伪造浏览器 User-Agent。
4. Nasdaq Trader、Yahoo 日线和美国财政部 XML 当前无需密钥。免费服务的可用性和条款可能变化，使用前仍需复核供应商当前条款。

`.env` 已被 Git 忽略；不要把密钥写进源码、截图、日志或前端 `VITE_*` 变量。检查配置状态时访问：

```bash
curl -s http://127.0.0.1:8000/api/v1/providers/status
node scripts/verify-no-secret.mjs
```

状态接口只显示 `configured`、健康状态、更新时间和说明。要关闭实时源，停止 API、清空 `.env` 中两项 Alpaca key 后重新启动；不需要删除数据库或快照。仅在测试时可以设置 `NORTHSTAR_E2E_QUOTES=1`，生产和个人研究运行都不应设置它。

完成配置后的推荐顺序：

```bash
cp .env.example .env
make db-upgrade
make live
make api
make web
```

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
- Alpaca 断线：QuoteHub 以 1/2/4/8/16/30 秒上限退避重连；若已配置 Twelve Data，监控值会降级为 REST 延迟报价。网页保留价格并明确显示“延迟/已过期”，不隐藏内容。
- SEC 403/429：检查 User-Agent 是否包含真实联系邮箱，停止并发抓取，等待访问恢复。SEC 官方总上限是每秒 10 次，本项目节奏更保守。
- schema_changed：停止把新响应提升为有效快照，查看 `GET /api/v1/providers/status` 后升级映射与测试；不要靠跳过校验强行写库。

免费行情刷新失败时，网页会继续保留演示模式；旧的有效 live 快照也不会被半成品覆盖。若端口占用，先检查 8000 和 5173 的既有进程。运行数据可整体备份 `runtime/`，其中 SQLite 保存元数据和最新报价，`snapshots/` 保存 Parquet 和校验清单。

## 真实供应商冒烟测试与使用边界

只有在本地 `.env` 已配置全部三个可选来源，并明确接受向官方端点发出少量请求时，才运行：

```bash
NORTHSTAR_LIVE_SMOKE=1 backend/.venv/bin/pytest \
  backend/tests/integration/test_official_provider_smoke.py -m integration -q
```

它检查一个 AAPL Alpaca 行情、一个 Twelve Data 收盘价、一个 SEC Company Fact 结果和一组 Treasury 利率，且不打印凭据。默认测试套件会跳过它。

当前配置用于个人研究原型，不构成投资建议，也不授予向客户展示或再分发数据的权利。进入私募、投顾或商业 SaaS 阶段前，应另行采购全市场 SIP、点时基本面、公司行动和退市数据，确认展示/缓存/再分发授权，并建立独立的下单、盘前盘后、熔断、审计和人工复核机制。
