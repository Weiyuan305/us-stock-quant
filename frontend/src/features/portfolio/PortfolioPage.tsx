import { useCallback, useEffect, useState } from "react";
import type { PortfolioAnalysis, PortfolioInput } from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";
import { CorrelationMatrix } from "../../components/CorrelationMatrix";
import { MetricTile } from "../../components/MetricTile";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";

const STARTER_CSV = "ticker,shares,cost_basis\nAAPL,10,\nMSFT,8,";

export function parsePortfolioCsv(value: string): { positions: PortfolioInput["positions"]; errors: string[] } {
  const positions: PortfolioInput["positions"] = [];
  const errors: string[] = [];
  value.split(/\r?\n/).forEach((line, index) => {
    const trimmed = line.trim();
    if (!trimmed || (index === 0 && /^ticker\s*,/i.test(trimmed))) return;
    const [rawTicker = "", rawShares = "", rawCost = ""] = trimmed.split(",").map((item) => item.trim());
    const ticker = rawTicker.toUpperCase().replace(".", "-");
    const shares = Number(rawShares);
    const cost = rawCost === "" ? undefined : Number(rawCost);
    if (!/^[A-Z][A-Z0-9-]{0,15}$/.test(ticker) || !Number.isFinite(shares) || shares <= 0 || (cost !== undefined && (!Number.isFinite(cost) || cost <= 0))) {
      errors.push(`第 ${index + 1} 行格式无效：${trimmed}`);
      return;
    }
    positions.push({ ticker, shares, ...(cost === undefined ? {} : { cost_basis: cost }) });
  });
  return { positions, errors };
}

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
  const [name, setName] = useState("我的组合");
  const [csv, setCsv] = useState(STARTER_CSV);
  const [analysis, setAnalysis] = useState<PortfolioAnalysis | null>(null);
  const [messages, setMessages] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!remote.data) return;
    if (remote.data.portfolio) {
      setName(remote.data.portfolio.name);
      setCsv(["ticker,shares,cost_basis", ...remote.data.portfolio.positions.map((position) => `${position.ticker},${position.shares},${position.cost_basis ?? ""}`)].join("\n"));
    }
    setAnalysis(remote.data.analysis);
  }, [remote.data]);

  const submit = async () => {
    const parsed = parsePortfolioCsv(csv);
    if (parsed.positions.length === 0) {
      setMessages(parsed.errors.length ? parsed.errors : ["请至少填写一笔有效持仓。"]);
      return;
    }
    setSubmitting(true);
    setMessages(parsed.errors);
    try {
      const imported = await api.importPortfolio({ name: name.trim() || "我的组合", positions: parsed.positions });
      const next = await api.portfolioAnalysis(imported.id);
      setAnalysis(next);
      setMessages([...parsed.errors, ...(imported.invalid_tickers.length ? [`未识别代码：${imported.invalid_tickers.join("、")}。这些行未进入分析。`] : [])]);
    } catch (error) {
      setMessages([...parsed.errors, error instanceof Error ? error.message : "组合分析失败。"]);
    } finally {
      setSubmitting(false);
    }
  };

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在读取持仓" /></main>;
  if (remote.error) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  return (
    <main className="page-shell portfolio-page" id="main-content">
      <header className="page-heading portfolio-heading"><div><p className="eyebrow">PORTFOLIO · LOCAL ONLY</p><h1>先看风险，<br />再谈收益。</h1><p className="lede">持仓只保存在本机，用于暴露、相关性与调仓研究；系统不会连接券商或执行真实交易。</p></div></header>

      <section className="priority-section import-card" aria-labelledby="import-heading">
        <div className="section-heading"><div><p className="section-kicker">01 · IMPORT</p><h2 id="import-heading">导入并检查持仓</h2></div><p>支持从表格复制 CSV；错误行不会丢掉其余有效持仓。</p></div>
        <div className="import-grid">
          <label>组合名称<input value={name} onChange={(event) => setName(event.target.value)} /></label>
          <label className="csv-field">CSV 持仓<textarea value={csv} onChange={(event) => setCsv(event.target.value)} rows={7} spellCheck={false} /></label>
          <div className="import-help"><strong>格式</strong><code>ticker,shares,cost_basis</code><p>成本价可留空。美股代码会自动转成大写，BRK.B 会标准化为 BRK-B。</p></div>
        </div>
        {messages.length > 0 && <div className="validation-stack" role="status">{messages.map((message) => <p key={message}>{message}</p>)}</div>}
        <button className="primary-button" type="button" disabled={submitting} onClick={submit}>{submitting ? "正在分析…" : "检查并分析"}</button>
      </section>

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
