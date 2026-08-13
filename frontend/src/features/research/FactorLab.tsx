import type { BacktestSummary, EquityPoint, FactorStudy } from "../../api/contracts";
import { EquityCurve } from "../../components/EquityCurve";

function asRecord(value: unknown): Record<string, unknown> { return typeof value === "object" && value !== null ? value as Record<string, unknown> : {}; }
function metric(value: unknown, digits = 2) { return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "—"; }
function pct(value: unknown) { return typeof value === "number" && Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : "—"; }
function usd(value: unknown) {
  return typeof value === "number" && Number.isFinite(value)
    ? `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
    : "—";
}
function multiple(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) ? `${value.toFixed(2)}x` : "—";
}

export function FactorLab({ studies, backtest, equity }: { studies: FactorStudy[]; backtest?: BacktestSummary; equity: EquityPoint[] }) {
  const study = studies[0];
  const metrics = asRecord(study?.metrics);
  const ic = asRecord(metrics.ic);
  const rankIc = asRecord(metrics.rank_ic);
  const icir = asRecord(metrics.icir);
  const spread = asRecord(metrics.spread);
  const full = asRecord(backtest?.metrics.full);
  const benchmark = asRecord(backtest?.metrics.benchmark);

  return (
    <section className="priority-section research-section" aria-labelledby="factor-heading">
      <div className="section-heading"><div><p className="section-kicker">03 · FACTOR LAB</p><h2 id="factor-heading">因子实验室</h2></div><p>先验证因子是否稳定，再观察组合级收益。</p></div>
      <div className="method-warning"><strong>历史回测暂不使用当前基本面</strong><p>免费数据无法提供可靠的点时基本面历史；当前基线仅使用当时可得的价格与成交量，防止未来信息泄漏。</p></div>
      {study ? <article className="factor-card">
        <header><div><span className="action-tag action-review">{study.factor.toUpperCase()}</span><h3>横截面预测力</h3></div><code title={study.checksum}>{study.checksum.slice(0, 12)}…</code></header>
        <div className="factor-metric-table" role="table" aria-label="因子指标">
          <div role="row"><strong role="columnheader">周期</strong><strong role="columnheader">IC</strong><strong role="columnheader">Rank IC</strong><strong role="columnheader">ICIR</strong><strong role="columnheader">多空差</strong></div>
          {[1, 5, 20].map((horizon) => <div role="row" key={horizon}><span>{horizon} 日</span><span>{metric(ic[horizon])}</span><span>{metric(rankIc[horizon])}</span><span>{metric(icir[horizon])}</span><span>{pct(spread[horizon])}</span></div>)}
        </div>
        <div className="factor-quality"><span><small>覆盖率</small><strong>{pct(metrics.coverage)}</strong></span><span><small>换手</small><strong>{pct(metrics.turnover)}</strong></span><span><small>方向稳定性</small><strong>{pct(metrics.stability)}</strong></span></div>
      </article> : <div className="empty-workspace compact"><h3>还没有因子研究</h3><p>运行后显示 IC、Rank IC、ICIR、分组收益和稳定性。</p></div>}

      <article className="backtest-card">
        <div className="section-heading"><div><p className="section-kicker">PRICE-ONLY BASELINE</p><h3>回测可信度</h3></div><span className="status-chip">月末信号 · 次日开盘</span></div>
        <EquityCurve points={equity} />
        <div className="backtest-metrics"><span><small>策略 CAGR</small><strong>{pct(full.cagr)}</strong></span><span><small>基准 CAGR</small><strong>{pct(benchmark.cagr)}</strong></span><span><small>Sharpe</small><strong>{metric(full.sharpe)}</strong></span><span><small>最大回撤</small><strong>{pct(full.maximum_drawdown)}</strong></span><span><small>累计交易成本</small><strong>{usd(full.costs)}</strong></span><span><small>累计换手</small><strong>{multiple(full.turnover)}</strong></span></div>
        <div className="credibility-grid"><p><strong>基准</strong>SPY 总收益路径</p><p><strong>成交假设</strong>信号后下一交易日开盘</p><p><strong>费用</strong>{String(backtest?.parameters.cost_bps ?? 15)} bps 单边</p><p><strong>股票池覆盖</strong>当前真实数据快照</p><p className="negative"><strong>退市历史缺失</strong>当前免费源不含完整退市证券，可能产生幸存者偏差。</p><p><strong>分段</strong>开发集与样本外独立展示</p></div>
      </article>
    </section>
  );
}
