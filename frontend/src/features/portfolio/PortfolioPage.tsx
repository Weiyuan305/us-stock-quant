import { useCallback, useEffect, useState } from "react";
import type { PortfolioAnalysis, PortfolioInput } from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";
import { CorrelationMatrix } from "../../components/CorrelationMatrix";
import { MetricTile } from "../../components/MetricTile";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";
import { PortfolioImportPanel } from "./PortfolioImportPanel";

function percentage(value: number) { return `${(value * 100).toFixed(1)}%`; }

function ExposureBars({ values }: { values: Record<string, number> }) {
  return <div className="exposure-list">{Object.entries(values).sort((a, b) => b[1] - a[1]).map(([label, value]) => <div className="exposure-row" key={label}><span><strong>{label}</strong><small>{percentage(value)}</small></span><div><i style={{ width: `${Math.min(100, value * 100)}%` }} /></div></div>)}</div>;
}

export function PortfolioPage() {
  const api = useApi();
  const initial = useCallback(async (signal: AbortSignal) => {
    const response = await api.defaultPortfolio(signal);
    const portfolio = response.portfolio as (PortfolioInput & { id?: string }) | null;
    const analysis = portfolio?.id ? await api.portfolioAnalysis(portfolio.id, signal) : null;
    return { portfolio, analysis };
  }, [api]);
  const remote = useRemote(initial, [initial]);
  const [analysis, setAnalysis] = useState<PortfolioAnalysis | null>(null);
  const [messages, setMessages] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!remote.data) return;
    setAnalysis(remote.data.analysis);
  }, [remote.data]);

  const submit = async (input: PortfolioInput) => {
    setSubmitting(true);
    setMessages([]);
    try {
      const imported = await api.importPortfolio(input);
      const next = await api.portfolioAnalysis(imported.id);
      setAnalysis(next);
      setMessages(imported.invalid_tickers.length
        ? [`未识别代码：${imported.invalid_tickers.join("、")}。这些行未进入分析。`]
        : []);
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
        submitting={submitting}
        messages={messages}
        onSubmit={submit}
      />

      {analysis ? <PortfolioDiagnostics analysis={analysis} /> : <section className="empty-workspace"><p className="section-kicker">READY WHEN YOU ARE</p><h2>导入后生成组合诊断</h2><p>你会看到波动率、Beta、回撤、集中度、相关性以及研究层面的建议动作。</p></section>}
    </main>
  );
}

function PortfolioDiagnostics({ analysis }: { analysis: PortfolioAnalysis }) {
  const concentrationHigh = analysis.position_concentration > 0.25 || Object.values(analysis.sector_weights).some((value) => value > 0.4);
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

    <section className="priority-section portfolio-panels" aria-label="持仓风险明细">
      <article><div className="section-heading"><div><p className="section-kicker">EXPOSURE</p><h2>持仓与行业暴露</h2></div></div><h3>持仓权重</h3><ExposureBars values={analysis.weights} /><h3>行业权重</h3><ExposureBars values={analysis.sector_weights} /></article>
      <article><div className="section-heading"><div><p className="section-kicker">DEPENDENCY</p><h2>相关性矩阵</h2></div></div><p className="panel-copy">越接近 1，股票越可能同时涨跌；高相关持仓不能提供充分分散。</p><CorrelationMatrix matrix={analysis.correlation} /></article>
      <article><div className="section-heading"><div><p className="section-kicker">CONTRIBUTION</p><h2>风险贡献</h2></div></div><p className="panel-copy">权重不等于风险。这里显示每只股票对组合波动的实际贡献。</p><ExposureBars values={analysis.risk_contributions} /></article>
    </section>

    <section className="priority-section" aria-labelledby="actions-heading">
      <div className="section-heading"><div><p className="section-kicker">03 · PLAN</p><h2 id="actions-heading">建议动作</h2></div><div className="turnover-callout"><span>预计换手</span><strong>{percentage(analysis.turnover)}</strong></div></div>
      <div className="portfolio-actions">{analysis.actions.slice(0, 20).map((item) => <article key={`${item.ticker}-${item.action}`}><span className={`action-tag action-${item.action}`}>{item.action.toUpperCase()}</span><strong>{item.ticker}</strong><p>{item.reason}</p></article>)}</div>
      <p className="compliance-note">这是研究层面的目标组合比较，不构成投资建议，也不会执行下单。</p>
    </section>
  </>;
}
