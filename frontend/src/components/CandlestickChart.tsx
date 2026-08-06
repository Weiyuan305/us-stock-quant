import { useMemo, useState } from "react";
import type { PriceBar } from "../api/contracts";

export type CandlePeriod = "day" | "week" | "month";
export type AggregatedBar = PriceBar & { sourceCount: number };

function periodKey(session: string, period: CandlePeriod): string {
  const date = new Date(`${session}T00:00:00Z`);
  if (period === "day") return session;
  if (period === "month") return `${date.getUTCFullYear()}-${date.getUTCMonth() + 1}`;
  const day = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - day);
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  const week = Math.ceil(((date.getTime() - yearStart.getTime()) / 86_400_000 + 1) / 7);
  return `${date.getUTCFullYear()}-W${week}`;
}

export function aggregateBars(bars: PriceBar[], period: CandlePeriod): AggregatedBar[] {
  const groups = new Map<string, PriceBar[]>();
  for (const bar of bars) {
    const key = periodKey(bar.session, period);
    groups.set(key, [...(groups.get(key) ?? []), bar]);
  }
  return [...groups.values()].map((group) => ({
    session: group.at(-1)!.session,
    open: group[0].open,
    high: Math.max(...group.map((bar) => bar.high)),
    low: Math.min(...group.map((bar) => bar.low)),
    close: group.at(-1)!.close,
    adjusted_close: group.at(-1)!.adjusted_close,
    volume: group.reduce((sum, bar) => sum + bar.volume, 0),
    sourceCount: group.length,
  }));
}

function movingAverage(values: number[], window: number): Array<number | null> {
  return values.map((_, index) => {
    if (index + 1 < window) return null;
    return values.slice(index + 1 - window, index + 1).reduce((sum, value) => sum + value, 0) / window;
  });
}

export function CandlestickChart({ bars, ticker }: { bars: PriceBar[]; ticker: string }) {
  const [period, setPeriod] = useState<CandlePeriod>("day");
  const plotted = useMemo(() => aggregateBars(bars, period), [bars, period]);
  const width = 1000;
  const priceHeight = 300;
  const volumeTop = 330;
  const volumeHeight = 72;
  const padding = 22;
  const lows = plotted.map((bar) => bar.low);
  const highs = plotted.map((bar) => bar.high);
  const minimum = Math.min(...lows);
  const maximum = Math.max(...highs);
  const priceRange = Math.max(maximum - minimum, maximum * 0.01, 1);
  const step = (width - padding * 2) / Math.max(1, plotted.length);
  const candleWidth = Math.max(1.5, Math.min(9, step * 0.62));
  const maxVolume = Math.max(...plotted.map((bar) => bar.volume), 1);
  const y = (value: number) => padding + (maximum - value) / priceRange * (priceHeight - padding * 2);
  const x = (index: number) => padding + step * (index + 0.5);
  const ma20 = movingAverage(plotted.map((bar) => bar.adjusted_close), 20);
  const ma60 = movingAverage(plotted.map((bar) => bar.adjusted_close), 60);
  const path = (values: Array<number | null>) => values.map((value, index) => value === null ? "" : `${values.slice(0, index).some((item) => item !== null) ? "L" : "M"}${x(index).toFixed(2)},${y(value).toFixed(2)}`).filter(Boolean).join(" ");

  return (
    <div className="candlestick-chart">
      <div className="chart-toolbar">
        <div className="segmented-control" aria-label="K 线周期">
          {(["day", "week", "month"] as const).map((value) => (
            <button key={value} type="button" aria-pressed={period === value} onClick={() => setPeriod(value)}>
              {value === "day" ? "日线" : value === "week" ? "周线" : "月线"}
            </button>
          ))}
        </div>
        <div className="chart-legend"><span className="legend-ma20">MA20</span><span className="legend-ma60">MA60</span><span>成交量</span></div>
      </div>
      <svg viewBox={`0 0 ${width} 420`} role="img" aria-label={`${ticker} ${period === "day" ? "日" : period === "week" ? "周" : "月"} K 线图`}>
        <line className="chart-separator" x1={padding} y1="315" x2={width - padding} y2="315" />
        {plotted.map((bar, index) => {
          const bullish = bar.close >= bar.open;
          const bodyTop = y(Math.max(bar.open, bar.close));
          const bodyHeight = Math.max(1, Math.abs(y(bar.open) - y(bar.close)));
          return (
            <g key={`${bar.session}-${index}`} data-testid="candle" data-direction={bullish ? "up" : "down"}>
              <line className={bullish ? "candle-up" : "candle-down"} x1={x(index)} y1={y(bar.high)} x2={x(index)} y2={y(bar.low)} />
              <rect className={bullish ? "candle-up" : "candle-down"} x={x(index) - candleWidth / 2} y={bodyTop} width={candleWidth} height={bodyHeight} rx="0.7" />
              <rect data-testid="volume-bar" className={bullish ? "volume-up" : "volume-down"} x={x(index) - candleWidth / 2} y={volumeTop + volumeHeight * (1 - bar.volume / maxVolume)} width={candleWidth} height={Math.max(1, volumeHeight * bar.volume / maxVolume)} rx="0.7" />
            </g>
          );
        })}
        <path data-testid="ma20-path" className="ma20-line" d={path(ma20)} />
        <path data-testid="ma60-path" className="ma60-line" d={path(ma60)} />
      </svg>
      <details className="chart-data-table">
        <summary>查看价格数据表</summary>
        <div className="table-scroll"><table><thead><tr><th>日期</th><th>开</th><th>高</th><th>低</th><th>收</th><th>成交量</th></tr></thead><tbody>{plotted.slice(-30).map((bar) => <tr key={bar.session}><td>{bar.session}</td><td>{bar.open.toFixed(2)}</td><td>{bar.high.toFixed(2)}</td><td>{bar.low.toFixed(2)}</td><td>{bar.close.toFixed(2)}</td><td>{Math.round(bar.volume).toLocaleString()}</td></tr>)}</tbody></table></div>
      </details>
    </div>
  );
}
