# Northstar 架构

Northstar 是一个本地优先、研究优先的模块化单体。网页、API、量化领域核心和数据持久化边界清晰，未来 iPhone 与 macOS 客户端可以直接复用 `/api/v1`，而不用复制策略逻辑。

## 运行结构

```text
React Web / future iOS / future macOS
                 │
          typed /api/v1
                 │
 FastAPI routes + asynchronous RunManager
                 │
 application services (data, screen, portfolio, research)
                 │
 pure domain modules (factors, scoring, risk, backtest)
                 │
 SQLite metadata + immutable triggers + Parquet snapshots
                 │
 deterministic demo provider / optional Yahoo free provider
```

量化计算不依赖 FastAPI 或 React，可以由 CLI、测试、未来任务队列和原生客户端重复调用。`demo` 与 `live` 在数据库记录、快照目录、API 查询参数和信号清单中都有显式模式，不允许混算。

## 一致性与不可变性

- 数据先写临时快照，完成非空与文件校验后再原子提升；失败不会覆盖上一份有效快照。
- 筛选、回测、因子研究和信号通过快照 ID 与参数校验值复现。
- 实验、信号、事后收益和研究备注具有 SQLite `UPDATE/DELETE` 禁止触发器；备注只能新增。
- 同一个快照和策略的并发筛选依靠幂等键收敛到同一记录。
- 后台运行失败以结构化错误保存，网页轮询不会把半成品显示为成功。

## 客户端演进

网页使用四个一级信息域：今日决策、股票筛选、我的持仓、策略研究。iPhone 可以沿用底部四标签；macOS 可以沿用当前顶部导航或改为侧栏。图表、风险解释和研究清单都通过稳定数据合同传输，原生端只负责交互与展示。
