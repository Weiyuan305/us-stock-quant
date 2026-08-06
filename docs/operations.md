# 本地运行与维护

## 首次安装

要求 Python 3.12、Node.js 22+。在项目根目录执行：

```bash
python3.12 -m venv backend/.venv
make install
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

访问 `http://127.0.0.1:5173`。默认演示数据无需网络。网页右上角切换到“免费行情”时，会启动 Yahoo 免费数据刷新并在完成后自动生成筛选。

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
npm --prefix frontend audit
```

免费行情刷新失败时，网页会继续保留演示模式；旧的有效 live 快照也不会被半成品覆盖。若端口占用，先检查 8000 和 5173 的既有进程。运行数据可整体备份 `runtime/`，其中 SQLite 保存元数据，`snapshots/` 保存 Parquet 和校验清单。
