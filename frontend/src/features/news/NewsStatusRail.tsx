import { useEffect, useState } from "react";
import type {
  NewsEventSummary,
  NewsProviderState,
  NewsSnapshotSummary,
  NewsSourceStateSummary,
  NewsStatus,
} from "../../api/contracts";
import { formatNewsDateTime } from "./NewsEventCard";

const sourceStateLabels: Record<NewsProviderState, string> = {
  healthy: "健康",
  pending: "检查中",
  degraded: "部分可用",
  unavailable: "不可用",
  unconfigured: "未配置",
};

function SourceList({ sources }: { sources: NewsSourceStateSummary[] }) {
  return (
    <div className="news-source-list">
      {sources.map((source) => (
        <div className={`news-source-row source-${source.state}`} key={source.provider}>
          <span className="news-source-dot" aria-hidden="true" />
          <div>
            <strong>{source.provider}</strong>
            <span>{source.configured ? sourceStateLabels[source.state] : "未配置"}</span>
            <p>{source.message}</p>
            <small>{source.last_success_at ? `最近成功 ${formatNewsDateTime(source.last_success_at)}` : "暂无成功记录"}</small>
            {source.retry_after ? (
              <time dateTime={source.retry_after}>下次重试 {formatNewsDateTime(source.retry_after)}</time>
            ) : null}
          </div>
        </div>
      ))}
    </div>
  );
}

function uniqueAffected(events: NewsEventSummary[], kind: "holding" | "top30"): string[] {
  const symbols = new Set<string>();
  events.forEach((event) => event.symbols.forEach((symbol) => {
    if ((kind === "holding" && symbol.is_holding) || (kind === "top30" && symbol.is_top30)) {
      symbols.add(symbol.ticker);
    }
  }));
  return [...symbols];
}

function overallSourceLabel(sources: NewsSourceStateSummary[]): string {
  const configured = sources.filter((source) => source.configured);
  if (configured.length === 0) return "未配置";
  if (configured.every((source) => source.state === "unavailable")) return "不可用";
  if (configured.some((source) => source.state === "unavailable" || source.state === "degraded")) return "部分可用";
  if (configured.some((source) => source.state === "pending")) return "检查中";
  return configured.every((source) => source.state === "healthy") ? "健康" : "状态未知";
}

function sourceHealthInitiallyMobile(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(max-width: 760px)").matches;
}

export function NewsStatusRail({
  events,
  snapshot,
  status,
  statusUnavailable = false,
}: {
  events: NewsEventSummary[];
  snapshot: NewsSnapshotSummary | null;
  status: NewsStatus | null;
  statusUnavailable?: boolean;
}) {
  const holdings = uniqueAffected(events, "holding");
  const top30 = uniqueAffected(events, "top30");
  const trackedHoldings = snapshot?.holding_count
    ?? status?.last_successful_snapshot?.holding_count
    ?? 0;
  const [isMobile, setIsMobile] = useState(sourceHealthInitiallyMobile);
  const [sourceHealthOpen, setSourceHealthOpen] = useState(false);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(max-width: 760px)");
    const syncBreakpoint = (matches: boolean) => {
      setIsMobile(matches);
      if (matches) setSourceHealthOpen(false);
    };
    const syncBreakpointDefault = (event: MediaQueryListEvent) => syncBreakpoint(event.matches);
    syncBreakpoint(media.matches);
    media.addEventListener("change", syncBreakpointDefault);
    return () => media.removeEventListener("change", syncBreakpointDefault);
  }, []);

  const sourceHealthHeading = (
    <>
      <span><strong id="news-source-health-heading">来源健康</strong><small>{statusUnavailable ? "状态暂不可用" : status ? `${status.sources.length} 个来源` : "正在载入"}</small></span>
      <span className={`news-source-overall ${status ? `overall-${overallSourceLabel(status.sources)}` : ""}`}>
        {statusUnavailable ? "不可用" : status ? overallSourceLabel(status.sources) : "检查中"}
      </span>
      {isMobile ? <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m3 6 5 5 5-5" /></svg> : null}
    </>
  );
  const sourceHealthBody = status
    ? <SourceList sources={status.sources} />
    : <p className="news-source-unavailable">来源与覆盖状态暂不可用</p>;

  return (
    <aside className="news-decision-rail" aria-label="新闻决策信息">
      <section className="news-rail-group news-affected-group" aria-label="当前已加载事件影响">
        <div className="news-rail-row">
          <div><h2>持仓受影响</h2><p>当前加载新闻涉及 {holdings.length} 只 · 已跟踪持仓 {trackedHoldings} 只</p></div>
          <strong className="news-rail-value">{holdings.length}</strong>
        </div>
        <div className="news-rail-row">
          <div><h2>Top 30 受影响</h2><p>当前已加载事件 · {top30.length} 只股票</p></div>
          <strong className="news-rail-value">{top30.length}</strong>
        </div>
        <div className="news-rail-row">
          <div>
            <h2>临近财报</h2>
            <p>{status?.upcoming_earnings.state === "available" ? `${status.upcoming_earnings.count} 个待发生事件` : "暂不可用"}</p>
          </div>
          <strong className="news-rail-value">{status?.upcoming_earnings.state === "available" ? status.upcoming_earnings.count : "—"}</strong>
        </div>
      </section>

      <section className="news-coverage-card" aria-labelledby="news-coverage-heading">
        <h2 id="news-coverage-heading">股票池覆盖</h2>
        {status ? (
          <>
            <strong>已检查 {status.coverage.symbols_checked}/{status.coverage.universe_count}</strong>
            <p>{status.coverage.symbols_pending > 0 ? `仍待检查 ${status.coverage.symbols_pending} 只股票` : "本轮股票池检查完成"}</p>
          </>
        ) : <p>覆盖状态暂不可用</p>}
      </section>

      {isMobile ? (
        <details
          className="news-source-health"
          open={sourceHealthOpen}
          aria-labelledby="news-source-health-heading"
          onToggle={(event) => setSourceHealthOpen(event.currentTarget.open)}
        >
          <summary className="news-source-health-heading">{sourceHealthHeading}</summary>
          {sourceHealthBody}
        </details>
      ) : (
        <section className="news-source-health" aria-labelledby="news-source-health-heading">
          <div className="news-source-health-heading">{sourceHealthHeading}</div>
          {sourceHealthBody}
        </section>
      )}
    </aside>
  );
}

export { overallSourceLabel };
