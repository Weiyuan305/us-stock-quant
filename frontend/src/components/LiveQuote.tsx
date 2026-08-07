import type { QuoteLatency, RealtimeQuote } from "../api/contracts";

const stateLabels: Record<QuoteLatency, string> = {
  realtime: "实时",
  delayed: "延迟",
  stale: "已过期",
  unavailable: "不可用",
};

const providerLabels: Record<string, string> = {
  alpaca: "Alpaca IEX",
  "twelve-data": "Twelve Data",
};

export function LiveQuote({
  quote,
  referencePrice,
  compact = false,
}: {
  quote: RealtimeQuote | null;
  referencePrice?: number;
  compact?: boolean;
}) {
  const price = quote?.price ?? referencePrice;
  const state = quote?.latency_state ?? "unavailable";
  const change =
    price !== undefined && referencePrice !== undefined && referencePrice > 0
      ? price / referencePrice - 1
      : null;
  const source = quote ? (providerLabels[quote.provider] ?? quote.provider) : "日线参考价";
  const marketTime = quote
    ? new Intl.DateTimeFormat("zh-CN", {
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(quote.market_timestamp))
    : "最近收盘";

  return (
    <div
      className={`live-quote quote-${state}${compact ? " live-quote-compact" : ""}`}
      aria-live="polite"
    >
      <div className="live-quote-price">
        <strong>{price === undefined ? "—" : `$${price.toFixed(2)}`}</strong>
        <span className={change !== null && change < 0 ? "negative" : "positive"}>
          {change === null ? "—" : `${change >= 0 ? "+" : ""}${(change * 100).toFixed(2)}%`}
        </span>
      </div>
      <div className="live-quote-meta">
        <span className="quote-state-label">{stateLabels[state]}</span>
        <span>{source}</span>
        <time dateTime={quote?.market_timestamp}>{marketTime}</time>
      </div>
    </div>
  );
}
