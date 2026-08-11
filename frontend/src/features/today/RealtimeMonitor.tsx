import { useState } from "react";
import type {
  MarketAlert,
  RealtimeQuote,
  ScreeningRow,
} from "../../api/contracts";
import type { QuoteConnectionState } from "../../api/useQuotes";
import { LiveQuote } from "../../components/LiveQuote";

export function RealtimeMonitor({
  rows,
  quotes,
  alerts,
  connectionState,
  session,
}: {
  rows: ScreeningRow[];
  quotes: Record<string, RealtimeQuote>;
  alerts: MarketAlert[];
  connectionState: QuoteConnectionState;
  session: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const visible = expanded ? rows : rows.slice(0, 5);

  return (
    <section className="priority-section realtime-monitor" aria-labelledby="realtime-heading">
      <div className="section-heading">
        <div>
          <p className="section-kicker">04 · REALTIME</p>
          <h2 id="realtime-heading">实时监控</h2>
        </div>
        <div className="monitor-heading-meta">
          <span className={`connection-state connection-${connectionState}`}>
            {connectionState === "connected"
              ? "盘中连接正常"
              : connectionState === "unconfigured"
                ? "尚未配置"
                : connectionState === "reconnecting"
                  ? "正在重连"
                  : connectionState === "error"
                    ? "连接异常"
                    : "正在连接"}
          </span>
          <small>排名截至 {session} 收盘</small>
        </div>
      </div>

      {connectionState === "unconfigured" ? (
        <article className="realtime-setup-card">
          <div>
            <strong>实时行情尚未配置</strong>
            <p>每日筛选照常可用。需要盘中观察时，可免费注册并配置 Alpaca IEX。</p>
          </div>
          <a href="https://alpaca.markets/" target="_blank" rel="noreferrer">
            查看 Alpaca <span aria-hidden="true">↗</span>
          </a>
        </article>
      ) : (
        <>
          <div className="monitor-list">
            {visible.map((row) => {
              const tickerAlerts = alerts.filter((item) => item.ticker === row.ticker);
              return (
                <article className="monitor-row" key={row.ticker}>
                  <span className="rank-number">{String(row.rank).padStart(2, "0")}</span>
                  <div className="monitor-identity">
                    <strong>{row.ticker}</strong>
                    <small>{row.sector}</small>
                  </div>
                  <div className="monitor-daily-score">
                    <span>日线得分</span>
                    <strong>{Math.round(row.total_score)}</strong>
                  </div>
                  {tickerAlerts.length > 0 && (
                    <span className="monitor-alert">{tickerAlerts.length} 条观察提醒</span>
                  )}
                  <LiveQuote
                    quote={quotes[row.ticker] ?? null}
                    referencePrice={row.reference_price}
                    referenceSession={session}
                    compact
                  />
                </article>
              );
            })}
          </div>
          {rows.length > 5 && (
            <button
              type="button"
              className="monitor-expand"
              onClick={() => setExpanded((value) => !value)}
            >
              {expanded ? "收起" : "展开全部"}
            </button>
          )}
        </>
      )}
    </section>
  );
}
