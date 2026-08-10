import { useEffect, useMemo, useRef } from "react";
import type {
  NewsEventDetail as NewsEventDetailData,
  NewsEventSummary,
  NewsHorizon,
  NewsImpactDirection,
  NewsSafeErrorCode,
  NewsSymbolSummary,
} from "../../api/contracts";
import { eventTypeLabels, formatNewsDateTime, importanceLabels } from "./NewsEventCard";

const directionLabels: Record<NewsImpactDirection, string> = {
  positive: "正面",
  negative: "负面",
  mixed: "多空交织",
  uncertain: "尚不确定",
};

const horizonLabels: Record<NewsHorizon, string> = {
  intraday: "日内",
  days: "数日",
  weeks: "数周",
  long_term: "长期",
};

const safeAiErrorLabels: Record<NewsSafeErrorCode, string> = {
  invalid_ai_response: "AI 返回内容未通过结构校验。",
  ai_auth_failed: "AI 服务认证失败，请检查服务配置。",
  ai_rate_limited: "AI 请求达到频率限制，请稍后重试。",
  ai_unavailable: "AI 服务暂不可用。",
  ai_request_failed: "AI 请求未完成。",
  ai_analysis_failed: "AI 分析未完成。",
};

function chooseHandoffSymbol(symbols: NewsSymbolSummary[]): NewsSymbolSummary | null {
  const eligible = symbols.filter((symbol) => symbol.confidence >= 0.75);
  return eligible.find((symbol) => symbol.is_holding)
    ?? eligible.find((symbol) => symbol.is_top30)
    ?? eligible[0]
    ?? null;
}

function DetailList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <section className="news-ai-list">
      <h4>{title}</h4>
      <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </section>
  );
}

export function NewsEventDetail({
  selected,
  detail,
  loading,
  error,
  onClose,
}: {
  selected: NewsEventSummary;
  detail: NewsEventDetailData | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
}) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const handoff = useMemo(() => chooseHandoffSymbol((detail ?? selected).symbols), [detail, selected]);

  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    closeRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [onClose]);

  return (
    <div className="news-detail-backdrop">
      <section
        className="news-detail-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="news-detail-title"
      >
        <header className="news-detail-header">
          <div>
            <span className="news-detail-label">事件详情</span>
            <h2 id="news-detail-title">{selected.title}</h2>
          </div>
          <button ref={closeRef} type="button" className="news-detail-close" aria-label="关闭事件详情" onClick={onClose}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m4 4 12 12M16 4 4 16" /></svg>
          </button>
        </header>

        {loading ? <div className="news-detail-state"><span className="loading-orbit" aria-hidden="true" /><p>正在载入事件详情…</p></div> : null}
        {error ? <div className="news-detail-state" role="alert"><p>{error}</p></div> : null}

        {detail ? (
          <div className="news-detail-content">
            <div className="news-detail-audit-row">
              <span>{eventTypeLabels[detail.event_type]}</span>
              <span>{importanceLabels[detail.importance]} · {detail.importance_score} 分</span>
              <span>发布时间 {formatNewsDateTime(detail.published_at)}</span>
              {detail.event_at ? <span>事件时间 {formatNewsDateTime(detail.event_at)}</span> : null}
              <span>首次发现 {formatNewsDateTime(detail.first_seen_at)}</span>
              <span>{detail.source_count} 个来源</span>
              {detail.official ? <strong>官方</strong> : null}
              {detail.source_count >= 2 ? <strong>跨来源确认</strong> : null}
              {detail.conflicting_sources ? <strong>来源冲突</strong> : null}
            </div>

            <div className="news-detail-columns">
              <div className="news-detail-primary">
                <section className="news-detail-section">
                  <h3>重要性依据</h3>
                  <div className="news-reason-list">
                    {detail.importance_reasons.map((reason) => (
                      <div key={`${reason.rule}-${reason.points}`}>
                        <span aria-hidden="true">✓</span>
                        <strong>{reason.reason}</strong>
                        <p>{reason.points > 0 ? `重要性贡献 +${reason.points}` : `重要性贡献 ${reason.points}`}</p>
                      </div>
                    ))}
                  </div>
                </section>

                <section className="news-detail-section">
                  <h3>事件版本</h3>
                  <ol className="news-version-list">
                    {detail.versions.map((version) => (
                      <li key={version.id}>
                        <span className="news-version-dot" aria-hidden="true" />
                        <div>
                          <strong>版本 {version.version}{version.version === detail.version ? "（最新）" : ""}</strong>
                          <span>{eventTypeLabels[version.event_type]} · {importanceLabels[version.importance]} {version.importance_score} 分 · {formatNewsDateTime(version.created_at)}</span>
                          <p>{version.title} · 发布时间 {formatNewsDateTime(version.published_at)}</p>
                        </div>
                      </li>
                    ))}
                  </ol>
                </section>
              </div>

              <div className="news-detail-secondary">
                <section className="news-detail-section">
                  <h3>关联股票</h3>
                  <div className="news-symbol-list">
                    {detail.symbols.map((symbol) => (
                      <div key={symbol.ticker}>
                        <strong>{symbol.ticker}</strong>
                        <span>{Math.round(symbol.confidence * 100)}% 置信度</span>
                        <p>{symbol.match_basis}{symbol.is_holding ? " · 持仓" : ""}{symbol.is_top30 ? " · Top 30" : ""}</p>
                      </div>
                    ))}
                  </div>
                </section>

                <section className="news-detail-section">
                  <h3>原始来源</h3>
                  <div className="news-original-sources">
                    {detail.sources.map((source) => (
                      <a key={source.id} href={source.url} target="_blank" rel="noreferrer">
                        <span><strong>{source.source_name}</strong><small>{formatNewsDateTime(source.published_at)}</small></span>
                        <p>{source.title}</p>
                        {source.excerpt ? <small>{source.excerpt}</small> : null}
                        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9 2h5v5M14 2 7 9M12 9v4H3V4h4" /></svg>
                      </a>
                    ))}
                  </div>
                </section>
              </div>
            </div>

            <section className="news-ai-analysis news-detail-section">
              <h3>AI 分析</h3>
              {detail.ai_analysis?.state === "succeeded" && detail.ai_analysis.analysis ? (
                <>
                  <p className="news-ai-meta">
                    提示 {detail.ai_analysis.prompt_version} · 模型 {detail.ai_analysis.model} · 事件版本 {detail.ai_analysis.event_version} · {formatNewsDateTime(detail.ai_analysis.created_at)}
                  </p>
                  <p className="news-ai-summary">{detail.ai_analysis.analysis.summary_zh}</p>
                  <dl className="news-ai-direction">
                    <div><dt>可能方向</dt><dd>{directionLabels[detail.ai_analysis.analysis.impact_direction]}</dd></div>
                    <div><dt>影响期限</dt><dd>{horizonLabels[detail.ai_analysis.analysis.horizon]}</dd></div>
                  </dl>
                  <div className="news-ai-grid">
                    <DetailList title="已确认事实" items={detail.ai_analysis.analysis.confirmed_facts} />
                    <DetailList title="催化因素" items={detail.ai_analysis.analysis.catalysts} />
                    <DetailList title="风险点" items={detail.ai_analysis.analysis.risks} />
                    <DetailList title="不确定性" items={detail.ai_analysis.analysis.uncertainties} />
                    <DetailList title="需要人工复核" items={detail.ai_analysis.analysis.needs_human_review} />
                  </div>
                </>
              ) : detail.ai_analysis?.state === "failed" && detail.ai_analysis.safe_error ? (
                <p className="news-ai-error">{safeAiErrorLabels[detail.ai_analysis.safe_error.code]}</p>
              ) : <p className="news-ai-empty">当前事件尚无 AI 分析。</p>}

              {handoff ? (
                <a className="news-ai-handoff" href={`/ai-research?symbol=${encodeURIComponent(handoff.ticker)}`}>
                  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9 2h5v5M14 2 7 9M12 9v4H3V4h4" /></svg>
                  用 AI 深度分析（{handoff.ticker}）
                </a>
              ) : null}
            </section>
          </div>
        ) : null}
      </section>
    </div>
  );
}
