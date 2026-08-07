# Northstar 架构

Northstar 是一个本地优先、研究优先的模块化单体。网页、API、量化领域核心和数据持久化边界清晰，未来 iPhone 与 macOS 客户端可以直接复用 `/api/v1`，而不用复制策略逻辑。

## 运行结构

```text
 React Web / future iOS / future macOS
                 │ HTTP + WebSocket
          typed /api/v1
                 │
 FastAPI routes + RunManager + QuoteHub
                 │
 application services (coordinator, screen, portfolio, alerts)
                 │
 pure domain modules (factors, scoring, risk, backtest)
                 │
 SQLite metadata/latest quotes + immutable Parquet snapshots
                 │
 ┌──────────── daily snapshot ────────────┐  ┌── intraday ──┐
 Yahoo bars · Nasdaq listings · SEC facts   Alpaca IEX stream
 US Treasury rates · Twelve close check     Twelve REST fallback
```

量化计算不依赖 FastAPI 或 React，可以由 CLI、测试、未来任务队列和原生客户端重复调用。`demo` 与 `live` 在数据库记录、快照目录、API 查询参数和信号清单中都有显式模式，不允许混算。

## 一致性与不可变性

- 数据先写临时快照，完成非空与文件校验后再原子提升；失败不会覆盖上一份有效快照。
- 筛选、回测、因子研究和信号通过快照 ID 与参数校验值复现。
- 实验、信号、事后收益和研究备注具有 SQLite `UPDATE/DELETE` 禁止触发器；备注只能新增。
- 同一个快照和策略的并发筛选依靠幂等键收敛到同一记录。
- 后台运行失败以结构化错误保存，网页轮询不会把半成品显示为成功。

## 两条数据时间线

`DailySnapshotCoordinator` 负责可复现的研究快照。Yahoo 提供复权日线，Nasdaq Trader 提供当前上市名单，SEC 提供带申报时间的可选基本面，美国财政部提供官方利率，Twelve Data 在配置后用于独立收盘价抽查。只要关键日线失败，本次候选快照就不会提升；可选来源失败会记录为 `partial`，不会伪装为成功。

`QuoteHub` 负责易失的盘中观察。配置 Alpaca 后，它订阅免费 IEX WebSocket；断线按有界退避重连，并用 Twelve Data REST 报价补位。最新报价与风险提醒写入 SQLite，WebSocket 将同一标准合同推给网页和未来客户端。盘中行情不会写回日线因子或改动已发布排名，避免把不同可得时点的数据混为一谈。

`GET /api/v1/providers/status` 是唯一的数据源健康合同，只返回配置布尔值、状态、来源时间和安全说明，不返回密钥。`NORTHSTAR_E2E_QUOTES=1` 只用于自动化测试，正式容器在未显式设置时永远不会选择测试行情源。

## 客户端演进

网页使用四个一级信息域：今日决策、股票筛选、我的持仓、策略研究。iPhone 可以沿用底部四标签；macOS 可以沿用当前顶部导航或改为侧栏。图表、风险解释和研究清单都通过稳定数据合同传输，原生端只负责交互与展示。
