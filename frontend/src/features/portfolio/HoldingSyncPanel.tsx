import type { PortfolioHoldingSync, SafeHoldingError } from "../../api/contracts";

interface HoldingSyncPanelProps {
  status: PortfolioHoldingSync | null;
  loading: boolean;
  retrying: boolean;
  error: unknown;
  onRetry: () => void | Promise<void>;
}

const STAGE_LABELS = {
  validating: "验证代码",
  prices: "同步行情",
  fundamentals: "同步基本面",
  news: "同步新闻",
  decision: "生成专项分析",
  complete: "数据准备完成",
} as const;

const SOURCE_LABELS: Record<string, string> = {
  yahoo: "Yahoo",
  massive: "Massive",
  "sec-edgar": "SEC EDGAR",
  unavailable: "基本面暂不可用",
};

const ERROR_LABELS: Record<SafeHoldingError["code"], string> = {
  invalid_ticker: "不是可识别的美国上市代码",
  inactive_listing: "该股票当前不是活跃上市状态",
  identity_unavailable: "上市身份数据暂不可用",
  history_unavailable: "历史行情暂不可用",
  history_insufficient: "有效历史少于 253 个交易日",
  fundamentals_unavailable: "基本面数据暂不可用",
  news_unavailable: "持仓新闻暂不可用",
  decision_unavailable: "专项分析暂不可用",
  sync_interrupted: "上次同步被本机重启中断",
  sync_failed: "本次同步未完成",
};

function sourceEvidence(sources: Record<string, string>) {
  return Object.values(sources)
    .map((source) => SOURCE_LABELS[source] ?? source)
    .join(" · ");
}

export function HoldingSyncPanel({
  status,
  loading,
  retrying,
  error,
  onRetry,
}: HoldingSyncPanelProps) {
  if (!status && !loading && !error) return null;
  return (
    <section className="priority-section holding-sync-panel" aria-labelledby="holding-sync-title">
      <div className="section-heading">
        <div>
          <p className="section-kicker">HOLDINGS · DATA PIPELINE</p>
          <h2 id="holding-sync-title">持仓数据准备</h2>
        </div>
        <p>仅补充你持有但不在固定研究池中的股票。</p>
      </div>
      <div className="holding-sync-live" role="status" aria-live="polite">
        {loading && !status ? <p>正在读取持仓同步状态…</p> : null}
        {error && !status ? <p>暂时无法读取同步状态，可稍后重试。</p> : null}
        {status?.items.map((item) => {
          const usable = item.state === "ready" || item.state === "partial";
          const failed = item.state === "failed";
          const evidence = sourceEvidence(item.sources);
          return (
            <article className={`holding-sync-item state-${item.state}`} key={item.ticker}>
              <div className="holding-sync-primary">
                <strong>
                  {item.ticker} {usable ? "数据可用" : failed ? "数据待修复" : "正在准备"}
                </strong>
                <span>{STAGE_LABELS[item.stage]}</span>
              </div>
              <div className="holding-sync-evidence">
                {evidence ? <span>{evidence}</span> : <span>等待真实数据源</span>}
                {item.data_as_of ? (
                  <time dateTime={item.data_as_of}>数据截至 {item.data_as_of}</time>
                ) : null}
                {item.error ? <span>{ERROR_LABELS[item.error.code]}</span> : null}
              </div>
              {item.error?.retryable ? (
                <button
                  className="secondary-button holding-sync-retry"
                  type="button"
                  disabled={retrying}
                  onClick={() => void onRetry()}
                >
                  {retrying ? "正在重试…" : `重试 ${item.ticker}`}
                </button>
              ) : null}
            </article>
          );
        })}
      </div>
    </section>
  );
}
