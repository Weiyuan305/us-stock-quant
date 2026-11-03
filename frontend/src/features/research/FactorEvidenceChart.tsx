import type { FactorEvidence } from "../../api/contracts";

const SERIES = [
  ["candidate", "候选净值", "factor-line-candidate"],
  ["SPY", "SPY", "factor-line-spy"],
  ["investable_equal_weight", "同期可投资股票池等权", "factor-line-equal"],
] as const;

function lastValue(points: FactorEvidence["equity"], key: typeof SERIES[number][0]): number | null {
  for (let index = points.length - 1; index >= 0; index -= 1) {
    const value = points[index][key];
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return null;
}

function percentFromOne(value: number | null): string {
  return value === null ? "不可用" : `${((value - 1) * 100).toFixed(2)}%`;
}

export function FactorEvidenceChart({ evidence }: { evidence: FactorEvidence }) {
  const values = evidence.equity.flatMap((point) => SERIES.flatMap(([key]) => {
    const value = point[key];
    return typeof value === "number" && Number.isFinite(value) ? [value] : [];
  }));
  const minimum = values.length ? Math.min(...values) : 0;
  const maximum = values.length ? Math.max(...values) : 1;
  const span = Math.max(maximum - minimum, 1e-9);
  const path = (key: typeof SERIES[number][0]) => evidence.equity.flatMap((point, index) => {
    const value = point[key];
    if (typeof value !== "number" || !Number.isFinite(value)) return [];
    const x = evidence.equity.length <= 1 ? 0 : index / (evidence.equity.length - 1) * 1000;
    const y = 260 - ((value - minimum) / span) * 240;
    return [`${x.toFixed(2)},${y.toFixed(2)}`];
  }).join(" ");

  return (
    <section className="factor-evidence-chart" aria-label="候选与双基准净值证据">
      <header><div><span>IMMUTABLE EQUITY EVIDENCE</span><h4>候选与双基准</h4></div><small>{evidence.equity.length} 个不可变交易日点</small></header>
      {evidence.equity.length ? <svg viewBox="0 0 1000 280" role="img" aria-label="候选净值、SPY 与同期可投资股票池等权曲线">
        {SERIES.map(([key, label, className]) => <polyline key={key} aria-label={label} className={className} points={path(key)} fill="none" vectorEffect="non-scaling-stroke" />)}
      </svg> : <p className="research-empty-copy">该因子尚未产生完整策略净值证据。</p>}
      <dl className="factor-evidence-legend">
        {SERIES.map(([key, label, className]) => <div key={key}><dt><i className={className} />{label}</dt><dd>{percentFromOne(lastValue(evidence.equity, key))}</dd></div>)}
      </dl>
    </section>
  );
}
