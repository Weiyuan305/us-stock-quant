import type { MouseEvent } from "react";
import type { NewsEventSummary, NewsEventType, NewsImportance } from "../../api/contracts";

export const importanceLabels: Record<NewsImportance, string> = {
  critical: "重大",
  high: "高",
  normal: "常规",
  low_confidence: "低置信度",
};

const newsDateTimeFormatter = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

export const eventTypeLabels: Record<NewsEventType, string> = {
  sec_filing: "SEC 申报",
  earnings: "财报",
  guidance: "业绩指引",
  merger: "并购",
  regulatory: "监管",
  product: "产品",
  management: "管理层",
  macro: "宏观",
  recall: "召回",
  market: "市场动态",
  other: "其他",
};

export function formatNewsDateTime(value: string): string {
  return newsDateTimeFormatter.format(new Date(value));
}

export function NewsEventCard({
  event,
  onOpen,
}: {
  event: NewsEventSummary;
  onOpen: (event: NewsEventSummary, button: HTMLButtonElement) => void;
}) {
  const excerpt = event.summary ?? event.ai?.summary_zh ?? null;
  const corroborated = event.source_count >= 2;
  const handleOpen = (mouseEvent: MouseEvent<HTMLButtonElement>) => {
    onOpen(event, mouseEvent.currentTarget);
  };

  return (
    <article className={`news-event-card importance-${event.importance}`} data-testid="news-event-card">
      <span className="news-timeline-marker" aria-hidden="true" />
      <div className="news-event-badges" aria-label="事件审计状态">
        <span className={`importance-badge importance-${event.importance}`}>{importanceLabels[event.importance]}</span>
        {event.official ? <span className="official-badge">官方</span> : null}
        {corroborated ? <span className="corroborated-badge">跨来源确认</span> : null}
        {event.conflicting_sources ? <span className="conflict-badge">来源冲突</span> : null}
        {event.low_confidence ? <span className="review-badge">待复核</span> : null}
      </div>
      <h2>{event.title}</h2>
      <div className="news-event-meta">
        {event.symbols.map((symbol) => <span className="ticker-label" key={symbol.ticker}>{symbol.ticker}</span>)}
        <span>{eventTypeLabels[event.event_type]}</span>
        <span>发布时间 {formatNewsDateTime(event.published_at)}</span>
        <span>首次发现 {formatNewsDateTime(event.first_seen_at)}</span>
        <span>{event.source_count} 个来源</span>
      </div>
      {excerpt ? <p className="news-event-excerpt">{excerpt}</p> : null}
      <ul className="news-importance-reasons" aria-label="重要性依据摘要">
        {event.importance_reasons.map((reason) => (
          <li key={`${reason.rule}-${reason.points}`}>{reason.reason}</li>
        ))}
      </ul>
      <button
        type="button"
        className="news-detail-trigger"
        aria-label={`查看事件详情：${event.title}`}
        onClick={handleOpen}
      >
        <span>查看事件详情</span>
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3 5 5-5 5" /></svg>
      </button>
    </article>
  );
}
