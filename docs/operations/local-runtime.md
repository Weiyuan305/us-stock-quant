# 本机常驻研究运行

Northstar 的常驻形态是同一套 Python 3.12/FastAPI/SQLite 应用，不增加第二个 Python 环境或云端数据库。`com.northstar.api` 常驻提供 API 和已构建前端；`com.northstar.operations` 每 900 秒调用一次 `operations run-due`。是否真正运行由 XNYS 日历、纽约时区和收盘后 30 分钟门槛决定，同一 session 的成功运行不会重复。

## 安装

在项目根目录完成依赖、数据库与前端构建：

```bash
make install
make db-upgrade
npm --prefix frontend run build
mkdir -p runtime "$HOME/Library/LaunchAgents"
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime local-services render \
  --project "$PWD" \
  --python "$PWD/backend/.venv/bin/python" \
  --target "$HOME/Library/LaunchAgents"
scripts/install-local-services.py \
  --project "$PWD" \
  --runtime "$PWD/runtime" \
  --python "$PWD/backend/.venv/bin/python" \
  --target "$HOME/Library/LaunchAgents"
```

plist 只保存解释器、项目、runtime 和日志的绝对路径，不保存 `.env` 内容或任何 key。供应商配置继续由项目根目录的本地 `.env` 读取。

## 运行时间与顺序

每个已完成 XNYS 交易日收盘后 30 分钟，固定执行：schema 审计 → 前置备份 → LIVE 快照/筛选/决策原子发布 → 持仓覆盖 → 新闻 → SIP/公司行动证据 → 资本准备度 → 一致性健康 → 后置备份。漏开机后最多追赶 32 个交易日；超过上限会停止并要求人工检查，而不是制造成功记录。

查看安全状态：

```bash
backend/.venv/bin/python -m us_stock_quant.cli --runtime runtime operations status
backend/.venv/bin/python -m us_stock_quant.cli local-services status
curl -s http://127.0.0.1:8000/api/v1/operations/status
```

`healthy` 只表示当前 LIVE 全范围已有并通过校验的正式证据；`partial` 表示至少一项缺失或冲突；`stale` 也包括 receipt 范围小于当前股票池/持仓，不能只凭一段局部成功历史显示健康；`unavailable` 表示尚无可验证证据。月末观察 `N / 20` 与影子交易日 `N / 63` 来自持久化 20 日 LIVE 信号结果，不能通过重跑、demo 或手工改库增加。

卸载只停止并删除两个精确 label，不删除 runtime：

```bash
scripts/uninstall-local-services.py --target "$HOME/Library/LaunchAgents"
```

本运行链没有券商连接、订单端口或自动交易。所有股票、金额和股数仍是人工执行前的研究参考。
