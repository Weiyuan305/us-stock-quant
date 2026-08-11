import type { QuoteLatency, RealtimeQuote } from "../api/contracts";

const stateLabels: Record<QuoteLatency, string> = {
  realtime: "实时",
  delayed: "延迟",
  stale: "已过期",
  unavailable: "不可用",
};

const providerLabels: Record<string, string> = {
  alpaca: "Alpaca IEX",
  finnhub: "Finnhub",
  massive: "Massive",
  "twelve-data": "Twelve Data",
};

export function LiveQuote({
  quote,
  referencePrice,
  referenceSession,
  compact = false,
}: {
  quote: RealtimeQuote | null;
  referencePrice?: number;
  referenceSession?: string;
  compact?: boolean;
}) {
  const latestClose = Boolean(
    referenceSession
      && quote
      && quote.latency_state === "stale"
      && quote.market_session === "closed"
      && quote.market_timestamp.slice(0, 10) >= referenceSession,
  );
  const activeQuote = Boolean(
    quote
      && (!referenceSession
        || quote.latency_state === "realtime"
        || quote.latency_state === "delayed"
        || latestClose),
  );
  const dailyReference = Boolean(
    referenceSession && !activeQuote && referencePrice !== undefined,
  );
  const price = activeQuote ? quote!.price : referencePrice;
  const state = quote?.latency_state ?? "unavailable";
  const presentationState = latestClose || dailyReference ? "delayed" : state;
  const change =
    activeQuote && price !== undefined && referencePrice !== undefined && referencePrice > 0
      ? price / referencePrice - 1
      : null;
  const source = activeQuote && quote
    ? (providerLabels[quote.provider] ?? quote.provider)
    : dailyReference
      ? "Yahoo Finance"
      : "日线参考价";
  const marketTime = activeQuote && quote
    ? new Intl.DateTimeFormat("zh-CN", {
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(quote.market_timestamp))
    : referenceSession ?? "最近收盘";
  const stateLabel = latestClose
    ? "最近收盘"
    : dailyReference
      ? "排名收盘"
      : stateLabels[state];

  return (
    <div
      className={`live-quote quote-${presentationState}${compact ? " live-quote-compact" : ""}`}
      aria-live="polite"
    >
      <div className="live-quote-price">
        <strong>{price === undefined ? "—" : `$${price.toFixed(2)}`}</strong>
        <span className={change !== null && change < 0 ? "negative" : "positive"}>
          {change === null ? "—" : `${change >= 0 ? "+" : ""}${(change * 100).toFixed(2)}%`}
        </span>
      </div>
      <div className="live-quote-meta">
        <span className="quote-state-label">{stateLabel}</span>
        <span>{source}</span>
        <time dateTime={activeQuote ? quote?.market_timestamp : referenceSession}>{marketTime}</time>
      </div>
    </div>
  );
}
