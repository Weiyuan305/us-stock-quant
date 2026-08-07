import { useCallback, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { AppLink } from "../../app/App";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { CandlestickChart } from "../../components/CandlestickChart";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { ScoreBar } from "../../components/ScoreBar";
import { LiveQuote } from "../../components/LiveQuote";

export function StockDetailPage({ ticker }: { ticker: string }) {
  const api = useApi();
  const [range, setRange] = useState("1y");
  const load = useCallback(async (signal: AbortSignal) => {
    const [detail, bars, factors] = await Promise.all([
      api.stock(ticker, signal),
      api.stockBars(ticker, range, signal),
      api.stockFactors(ticker, signal),
    ]);
    return { detail, bars: bars.bars, factors };
  }, [api, range, ticker]);
  const remote = useRemote(load, [load]);
  const realtime = useQuotes([ticker]);

  if (remote.loading) return <main className="page-shell"><LoadingState label={`正在读取 ${ticker}`} /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;
  const { detail, bars, factors } = remote.data;

  return (
    <main className="page-shell stock-detail-page" id="main-content">
      <AppLink className="back-link" to="/screening">← 返回筛选股票</AppLink>
      <header className="stock-hero">
        <div><p className="eyebrow">{detail.sector}</p><h1>{detail.name}<span>{detail.ticker}</span></h1><p className="stock-meta">排名截至 {detail.session} 收盘 · 数据覆盖 {Math.round(factors.factor_coverage * 100)}%</p></div>
        <div className="stock-quote-stack"><div className="stock-quote"><strong>${detail.price.toFixed(2)}</strong><span className={detail.change >= 0 ? "positive" : "negative"}>{detail.change >= 0 ? "+" : ""}{(detail.change * 100).toFixed(2)}%</span><small>日线调整后收盘价</small></div><LiveQuote quote={realtime.quotes[ticker] ?? null} referencePrice={detail.price} /></div>
      </header>

      <section className="chart-panel" aria-labelledby="chart-heading">
        <div className="section-heading"><div><p className="section-kicker">PRICE ACTION</p><h2 id="chart-heading">K 线与成交量</h2></div><div className="segmented-control range-control" aria-label="图表范围">{["6m", "1y", "5y"].map((value) => <button type="button" key={value} aria-pressed={range === value} onClick={() => setRange(value)}>{value.toUpperCase()}</button>)}</div></div>
        <CandlestickChart bars={bars} ticker={ticker} />
      </section>

      <div className="stock-analysis-grid">
        <section className="factor-panel"><div className="section-heading"><div><p className="section-kicker">FACTOR PROFILE</p><h2>因子画像</h2></div><div className="hero-score"><strong>{Math.round(factors.total_score)}</strong><span>综合排名 #{factors.rank}</span></div></div><div className="factor-bars"><ScoreBar label="动量" value={factors.momentum_score} weight="35%" /><ScoreBar label="质量" value={factors.quality_score} weight="25%" /><ScoreBar label="估值" value={factors.value_score} weight="15%" /><ScoreBar label="风险" value={factors.risk_score} weight="25%" /></div></section>
        <section className="driver-panel"><p className="section-kicker">WHY IT RANKS</p><h2>排名解释</h2><div className="driver-list">{factors.positive_drivers.map((driver) => <div key={driver}><span className="driver-plus">+</span><p><strong>{driver}</strong><small>对当前横截面排名形成正贡献</small></p></div>)}<div><span className="driver-minus">!</span><p><strong>{factors.risk_driver}</strong><small>当前最需要继续观察的维度</small></p></div></div></section>
      </div>

      <section className="quality-panel"><div><p className="section-kicker">DATA INTEGRITY</p><h2>数据质量</h2></div><div className="quality-items"><div><span>资格状态</span><strong>{factors.eligible ? "通过" : "已排除"}</strong></div><div><span>因子覆盖</span><strong>{Math.round(factors.factor_coverage * 100)}%</strong></div><div><span>筛选状态</span><strong>{factors.status === "candidate" ? "候选" : factors.status === "watch" ? "观察" : "名单外"}</strong></div><div><span>基本面边界</span><strong>仅当前筛选</strong></div></div><p>当前基本面不会被回填进历史回测；价格基线回测只使用当时可见的历史价格和成分股信息。</p></section>
    </main>
  );
}
