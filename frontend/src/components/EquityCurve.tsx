import type { EquityPoint } from "../api/contracts";

function pathFor(values: number[], min: number, max: number, width: number, height: number) {
  const span = Math.max(max - min, 1e-9);
  return values.map((value, index) => {
    const x = values.length === 1 ? 0 : (index / (values.length - 1)) * width;
    const y = height - ((value - min) / span) * height;
    return `${index === 0 ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)}`;
  }).join(" ");
}

export function EquityCurve({ points }: { points: EquityPoint[] }) {
  if (points.length < 2) return <p className="empty-copy">生成回测后显示净值曲线。</p>;
  const width = 760;
  const height = 240;
  const values = points.flatMap((point) => [point.nav, point.benchmark_nav]);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const strategy = pathFor(points.map((point) => point.nav), min, max, width, height);
  const benchmark = pathFor(points.map((point) => point.benchmark_nav), min, max, width, height);

  return (
    <figure className="equity-figure">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="策略与基准净值曲线">
        <line x1="0" y1={height / 2} x2={width} y2={height / 2} className="chart-grid" />
        <path d={benchmark} className="equity-benchmark" />
        <path d={strategy} className="equity-strategy" />
      </svg>
      <figcaption><span><i className="legend-strategy" />策略</span><span><i className="legend-benchmark" />SPY 基准</span><small>{points[0].session} — {points.at(-1)?.session}</small></figcaption>
    </figure>
  );
}
