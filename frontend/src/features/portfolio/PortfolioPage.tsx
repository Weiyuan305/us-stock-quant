import { useCallback, useEffect, useRef, useState } from "react";
import type {
  PortfolioAnalysis,
  PortfolioInput,
  PositionDetail,
  RealtimeQuote,
} from "../../api/contracts";
import { useQuotes } from "../../api/useQuotes";
import { useApi } from "../../app/ApiProvider";
import { CorrelationMatrix } from "../../components/CorrelationMatrix";
import { MetricTile } from "../../components/MetricTile";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";
import { useHoldingSync } from "../../api/useHoldingSync";
import { ApiError } from "../../api/client";
import { PortfolioImportPanel } from "./PortfolioImportPanel";
import { HoldingSyncPanel } from "./HoldingSyncPanel";
import { AccountLedgerPanel } from "./AccountLedgerPanel";

function percentage(value: number) { return `${(value * 100).toFixed(1)}%`; }
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

const quoteProviderLabels: Record<string, string> = {
  alpaca: "Alpaca IEX",
  finnhub: "Finnhub",
  massive: "Massive",
  "twelve-data": "Twelve Data",
};

function quoteSource(quote: RealtimeQuote | undefined, referenceSession: string) {
  if (!quote || !Number.isFinite(quote.price) || quote.price <= 0) return "daily-reference";
  if (quote.latency_state === "realtime" || quote.latency_state === "delayed") {
    return "live-quote";
  }
  const quoteSession = quote.market_timestamp.slice(0, 10);
  if (
    quote.latency_state === "stale" &&
    quote.market_session === "closed" &&
    quoteSession >= referenceSession
  ) {
    return "latest-close";
  }
  return "daily-reference";
}

export function deriveRealtimePortfolio(
  positions: PositionDetail[],
  quotes: Record<string, RealtimeQuote>,
  referenceWeights: Record<string, number>,
  referenceSession: string,
) {
  const rows = positions.map((position) => {
    const quote = quotes[position.ticker];
    const source = quoteSource(quote, referenceSession);
    const usable = source !== "daily-reference";
    const price = usable ? quote.price : position.reference_price;
    const marketValue = position.shares * price;
    return {
      ...position,
      price,
      marketValue,
      referencePnl: position.shares * (price - position.reference_price),
      costPnl: position.cost_basis === null ? null : position.shares * (price - position.cost_basis),
      source,
      provider: usable ? quote.provider : null,
      marketTimestamp: usable ? quote.market_timestamp : null,
    };
  });
  const total = rows.reduce((sum, row) => sum + row.marketValue, 0);
  const weighted = rows.map((row) => ({
    ...row,
    liveWeight: total > 0 ? row.marketValue / total : 0,
    weightDrift: total > 0 ? row.marketValue / total - (referenceWeights[row.ticker] ?? 0) : 0,
  }));
  return {
    rows: weighted,
    total,
    concentration: Math.max(0, ...weighted.map((row) => row.liveWeight)),
  };
}

function ExposureBars({ values }: { values: Record<string, number> }) {
  return <div className="exposure-list">{Object.entries(values).sort((a, b) => b[1] - a[1]).map(([label, value]) => <div className="exposure-row" key={label}><span><strong>{label}</strong><small>{percentage(value)}</small></span><div><i style={{ width: `${Math.min(100, value * 100)}%` }} /></div></div>)}</div>;
}

export function PortfolioPage() {
  const api = useApi();
  const initial = useCallback(async (signal: AbortSignal) => {
    const response = await api.defaultPortfolio(signal);
    const portfolio = response.portfolio as (PortfolioInput & { id?: string }) | null;
    return { portfolio };
  }, [api]);
  const remote = useRemote(initial, [initial]);
  const [analysis, setAnalysis] = useState<PortfolioAnalysis | null>(null);
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [messages, setMessages] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [portfolioId, setPortfolioId] = useState<string | null>(null);
  const [showSync, setShowSync] = useState(false);
  const analysisRequest = useRef<AbortController | null>(null);
  const refreshedSyncKey = useRef<string | null>(null);
  const sync = useHoldingSync(showSync ? portfolioId : null);

  const loadAnalysis = useCallback(async (id: string) => {
    analysisRequest.current?.abort();
    const controller = new AbortController();
    analysisRequest.current = controller;
    setAnalysisLoading(true);
    try {
      const next = await api.portfolioAnalysis(id, controller.signal);
      if (!controller.signal.aborted) {
        setAnalysis(next);
        if (next.positions.some((position) => position.analysis_origin === "holding_overlay")) {
          setShowSync(true);
        }
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "portfolio_data_not_ready") {
        setAnalysis(null);
        setShowSync(true);
        return;
      }
      setMessages((current) => [
        ...current.filter((message) => message !== "组合分析暂时不可用。"),
        "组合分析暂时不可用。",
      ]);
    } finally {
      if (analysisRequest.current === controller) setAnalysisLoading(false);
    }
  }, [api]);

  useEffect(() => {
    if (!remote.data) return;
    const id = remote.data.portfolio?.id ?? null;
    setPortfolioId(id);
    if (id) void loadAnalysis(id);
    return () => analysisRequest.current?.abort();
  }, [loadAnalysis, remote.data]);

  useEffect(() => {
    if (!sync.status || sync.status.portfolio_id !== portfolioId) return;
    setShowSync(true);
    const usable = sync.status.items.some(
      (item) => item.state === "ready" || item.state === "partial",
    );
    const key = `${sync.status.run_id ?? "none"}:${sync.status.state}:${sync.status.items
      .map((item) => `${item.ticker}:${item.state}:${item.data_as_of ?? ""}`)
      .join("|")}`;
    if (usable && key !== refreshedSyncKey.current) {
      refreshedSyncKey.current = key;
      void loadAnalysis(sync.status.portfolio_id);
    }
  }, [loadAnalysis, sync.status]);
  const realtime = useQuotes(analysis?.positions.map((position) => position.ticker) ?? []);

  const submit = async (input: PortfolioInput) => {
    setSubmitting(true);
    setMessages([]);
    try {
      const imported = await api.importPortfolio(input);
      analysisRequest.current?.abort();
      setAnalysis(null);
      setPortfolioId(imported.id);
      setShowSync(imported.sync_state === "queued");
      refreshedSyncKey.current = null;
      setMessages(imported.invalid_tickers.length
        ? [`未识别代码：${imported.invalid_tickers.join("、")}。这些行未进入分析。`]
        : []);
      if (imported.sync_state !== "queued") void loadAnalysis(imported.id);
    } catch (error) {
      setMessages([error instanceof Error ? error.message : "组合分析失败。"]);
    } finally {
      setSubmitting(false);
    }
  };

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在读取持仓" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  return (
    <main className="page-shell portfolio-page" id="main-content">
      <header className="page-heading portfolio-heading"><div><p className="eyebrow">PORTFOLIO · LOCAL ONLY</p><h1>先看风险，<br />再谈收益。</h1><p className="lede">持仓只保存在本机，用于暴露、相关性与调仓研究；系统不会连接券商或执行真实交易。</p></div></header>

      <PortfolioImportPanel
        initialName={remote.data.portfolio?.name ?? "我的组合"}
        initialPositions={remote.data.portfolio?.positions ?? []}
        initialCashBalance={remote.data.portfolio?.cash_balance_usd ?? null}
        submitting={submitting}
        messages={messages}
        onSubmit={submit}
      />

      <AccountLedgerPanel
        portfolioId={portfolioId ?? remote.data.portfolio?.id ?? null}
        portfolioName={remote.data.portfolio?.name ?? "我的组合"}
      />

      {showSync || sync.status ? (
        <HoldingSyncPanel
          status={sync.status}
          loading={sync.loading}
          retrying={sync.retrying}
          error={sync.error}
          onRetry={sync.retry}
        />
      ) : null}

      {analysis ? (
        <PortfolioDiagnostics analysis={analysis} quotes={realtime.quotes} />
      ) : analysisLoading ? (
        <LoadingState label="正在生成持仓诊断" />
      ) : (
        <section className="empty-workspace"><p className="section-kicker">READY WHEN YOU ARE</p><h2>导入后生成组合诊断</h2><p>你会看到波动率、Beta、回撤、集中度、相关性以及研究层面的建议动作。</p></section>
      )}
    </main>
  );
}

function PortfolioDiagnostics({
  analysis,
  quotes,
}: {
  analysis: PortfolioAnalysis;
  quotes: Record<string, RealtimeQuote>;
}) {
  const concentrationHigh = analysis.position_concentration > 0.25 || Object.values(analysis.sector_weights).some((value) => value > 0.4);
  const live = deriveRealtimePortfolio(analysis.positions, quotes, analysis.weights, analysis.session);
  const liveQuoteCount = live.rows.filter((row) => row.source === "live-quote").length;
  const latestCloseCount = live.rows.filter((row) => row.source === "latest-close").length;
  const valuationSource = liveQuoteCount
    ? `盘中行情 ${liveQuoteCount}/${live.rows.length}`
    : latestCloseCount
      ? `最新收盘 ${latestCloseCount}/${live.rows.length}`
      : `日线参考 0/${live.rows.length}`;
  const providedCash = analysis.cash_balance_usd;
  const accountValue = live.total + (providedCash ?? 0);
  return <>
    <section className="priority-section" aria-labelledby="risk-heading">
      <div className="section-heading"><div><p className="section-kicker">02 · DIAGNOSE</p><h2 id="risk-heading">风险总览</h2></div><p>截至 {analysis.session}</p></div>
      <div className="metric-grid risk-metrics">
        <MetricTile label="年化波动" value={percentage(analysis.volatility)} detail="近 252 个交易日" />
        <MetricTile label="Beta" value={analysis.beta.toFixed(2)} detail="相对 SPY" />
        <MetricTile label="最大回撤" value={percentage(analysis.maximum_drawdown)} detail="历史路径" tone="negative" />
        <MetricTile label="单股集中度" value={percentage(analysis.position_concentration)} detail="最大持仓权重" tone={concentrationHigh ? "negative" : "positive"} />
      </div>
      {concentrationHigh && <div className="risk-warning"><strong>集中度偏高</strong><p>单股或行业权重超过审慎观察线。先理解风险来源，再决定是否调整。</p></div>}
    </section>

    <section className="priority-section live-portfolio-section" aria-labelledby="live-portfolio-heading">
      <div className="section-heading"><div><p className="section-kicker">INTRADAY · OBSERVE</p><h2 id="live-portfolio-heading">盘中估值</h2></div><p>估值来源：{valuationSource} · 集中度 {percentage(live.concentration)}（较收盘 {percentage(live.concentration - analysis.position_concentration)}）</p></div>
      <div className="portfolio-account-summary" aria-label="账户资产摘要">
        <div><span>持仓市值</span><strong>{usd.format(live.total)}</strong><small>按当前可用观察价</small></div>
        <div><span>可用现金</span><strong>{providedCash === null ? "未填写" : usd.format(providedCash)}</strong><small>{providedCash === null ? "今日决策不计额外现金" : "尚未投资的美元现金"}</small></div>
        <div><span>账户总资产</span><strong>{usd.format(accountValue)}</strong><small>持仓市值 + 已填写现金</small></div>
      </div>
      <div className="live-portfolio-list">
        {live.rows.map((row) => <article key={row.ticker}><div><strong>{row.ticker}</strong><small>{row.source === "latest-close" ? `最新收盘 · ${quoteProviderLabels[row.provider ?? ""] ?? row.provider}` : row.source === "live-quote" ? `盘中观察价 · ${quoteProviderLabels[row.provider ?? ""] ?? row.provider}` : `日线参考 · ${analysis.session}`}</small></div><span><small>观察价格</small><strong>${row.price.toFixed(2)}</strong></span><span><small>当前市值</small><strong>${row.marketValue.toLocaleString("en-US", { maximumFractionDigits: 0 })}</strong></span><span><small>较收盘</small><strong className={row.referencePnl < 0 ? "negative" : "positive"}>{row.referencePnl >= 0 ? "+" : ""}${row.referencePnl.toFixed(0)}</strong></span><span><small>实时权重 / 漂移</small><strong>{percentage(row.liveWeight)} · {row.weightDrift >= 0 ? "+" : ""}{percentage(row.weightDrift)}</strong></span></article>)}
      </div>
    </section>

    <section className="priority-section portfolio-panels" aria-label="持仓风险明细">
      <article><div className="section-heading"><div><p className="section-kicker">EXPOSURE</p><h2>持仓与行业暴露</h2></div></div><h3>持仓权重</h3><ExposureBars values={analysis.weights} /><h3>行业权重</h3><ExposureBars values={analysis.sector_weights} /></article>
      <article><div className="section-heading"><div><p className="section-kicker">DEPENDENCY</p><h2>相关性矩阵</h2></div></div><p className="panel-copy">越接近 1，股票越可能同时涨跌；高相关持仓不能提供充分分散。</p><CorrelationMatrix matrix={analysis.correlation} /></article>
      <article><div className="section-heading"><div><p className="section-kicker">CONTRIBUTION</p><h2>风险贡献</h2></div></div><p className="panel-copy">权重不等于风险。这里显示每只股票对组合波动的实际贡献。</p><ExposureBars values={analysis.risk_contributions} /></article>
    </section>

    <section className="priority-section" aria-labelledby="actions-heading">
      <div className="section-heading"><div><p className="section-kicker">03 · PLAN</p><h2 id="actions-heading">建议动作</h2></div><div className="turnover-callout"><span>预计换手</span><strong>{percentage(analysis.turnover)}</strong></div></div>
      <div className="portfolio-actions">{analysis.actions.slice(0, 20).map((item) => {
        const position = analysis.positions.find((candidate) => candidate.ticker === item.ticker);
        const overlay = position?.analysis_origin === "holding_overlay";
        return <article key={`${item.ticker}-${item.action}`}>
          <span className={`action-tag action-${item.action}`}>{item.action === "review" ? "专项复核" : item.action.toUpperCase()}</span>
          <strong>{item.ticker}</strong>
          {overlay ? <small>持仓专项分析</small> : null}
          <p>{item.reason}</p>
        </article>;
      })}</div>
      {(analysis.unavailable_positions ?? []).length ? <div className="holding-unavailable-list">
        {(analysis.unavailable_positions ?? []).map((item) => <article key={item.ticker}>
          <strong>{item.ticker} 尚未进入数值分析</strong>
          <p>状态：{item.sync_state} · 原因：{item.reason_code}</p>
        </article>)}
      </div> : null}
      <p className="compliance-note">这是研究层面的目标组合比较，不构成投资建议，也不会执行下单。</p>
    </section>
  </>;
}
