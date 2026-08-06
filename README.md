# Northstar · US Stock Quant

Northstar 是一个本地优先的美股选股、持仓诊断与策略研究工作台。第一版优先解决三个问题：今天应该关注哪些股票、已有持仓承担了什么风险、历史数据是否支持这套方法。

## 当前能力

- React 响应式网页，适配桌面、iPhone 尺寸和后续 macOS/iOS 客户端的信息结构；
- FastAPI `/api/v1` 接口与独立 Python 量化领域核心；
- 动量、质量、估值、风险四组因子和 Top 20 目标组合；
- 市场环境、持仓集中度、相关性、风险贡献和调仓建议；
- 月频价格基线回测、因子实验、不可变实验账本和模拟信号日记；
- 确定性的离线演示数据，以及网页内可切换的 Yahoo Finance 免费网络数据刷新。

系统不连接券商，不自动下单，也不承诺收益。免费 Yahoo 数据只适合个人研究；当前基本面不能用于历史回测。历史成分股参考仍可能缺少已退市证券的完整价格历史，报告会明确显示覆盖率。

## 本地环境

- Node.js 22 或更高版本
- Python 3.12（可选 Qlib 也要求使用受支持的 Python 版本）

```bash
cd /Users/weiyuan/jinrong/us-stock-quant
/Users/weiyuan/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 -m venv backend/.venv
make install
make db-upgrade
make demo
make verify
```

启动两个终端：

```bash
make api
make web
```

然后打开 [http://127.0.0.1:5173](http://127.0.0.1:5173)。完整离线演示模式不依赖购买 API。

右上角可从“演示数据”切换到“免费行情”。首次刷新会下载多年价格与当前基本面，可能需要数分钟并受到 Yahoo 免费源限流；失败时系统仍停留在演示模式。命令行也可执行 `make live`。

## 数据原则

- `demo` 和 `live` 快照物理与逻辑隔离，不能混合生成排名或信号；
- 数据缺少 1–3 个交易日时只允许查看缓存，超过 3 个交易日则阻止研究运行；
- 单只股票异常只排除该股票并显示原因，不掩盖为有效数据；
- 新快照先写入暂存区，校验通过后原子提升，失败时保留上一份有效快照；
- 实验、信号及其事后结果不可修改或删除，研究备注单独追加。

产品与技术设计见 [`docs/superpowers/specs/2026-08-06-us-stock-quant-mvp-design.md`](docs/superpowers/specs/2026-08-06-us-stock-quant-mvp-design.md)，逐项实现计划见 [`docs/superpowers/plans/2026-08-06-us-stock-quant-mvp.md`](docs/superpowers/plans/2026-08-06-us-stock-quant-mvp.md)。

进一步说明：

- [系统架构](docs/architecture.md)
- [数据与量化方法](docs/data-methodology.md)
- [安装、运行与维护](docs/operations.md)
