import type { AccountPerformance } from "../../api/contracts";

function percent(value: number | null) {
  return value === null ? "—" : `${(value * 100).toFixed(2)}%`;
}

export function AccountPerformancePanel({ performance }: { performance: AccountPerformance }) {
  if (performance.state === "insufficient_history") {
    return (
      <section className="account-performance is-insufficient" aria-label="账户绩效">
        <div><span>绩效证据</span><strong>历史不足，暂不计算收益率</strong></div>
        <p>至少需要两个完整日终估值快照。系统不会用零值或持仓成本冒充真实收益率。</p>
      </section>
    );
  }
  return (
    <section className="account-performance" aria-label="账户绩效">
      <div><span>时间加权收益</span><strong>{percent(performance.time_weighted_return)}</strong></div>
      <div><span>资金加权收益</span><strong>{percent(performance.money_weighted_return)}</strong></div>
      <div><span>同期 SPY</span><strong>{percent(performance.benchmark_return)}</strong></div>
      <small>{performance.snapshot_count} 个完整估值快照</small>
    </section>
  );
}
