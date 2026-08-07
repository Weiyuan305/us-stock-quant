import { useCallback } from "react";
import { useApi } from "../../app/ApiProvider";
import { AppLink } from "../../app/App";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { DataStatusBanner } from "../../components/DataStatusBanner";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { MetricTile } from "../../components/MetricTile";
import { RegimeGauge } from "../../components/RegimeGauge";
import { RealtimeMonitor } from "./RealtimeMonitor";

export function TodayPage() {
  const api = useApi();
  const load = useCallback(async (signal: AbortSignal) => {
    const [status, market, screening] = await Promise.all([
      api.dataStatus(signal),
      api.marketOverview(signal),
      api.latestScreening(signal),
    ]);
    return { status, market, screening };
  }, [api]);
  const remote = useRemote(load, [load]);
  const monitoringRows = remote.data?.screening.rows.filter(
    (row) => row.status === "candidate",
  ) ?? [];
  const realtime = useQuotes(monitoringRows.map((row) => row.ticker));

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在准备今日决策" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  const { status, market, screening } = remote.data;
  const candidates = screening.rows.filter((row) => row.status === "candidate").slice(0, 5);
  const regimeCopy = market.regime.label === "risk_on" ? "环境支持承担经过约束的股票风险" : market.regime.label === "risk_off" ? "优先保护资金，降低新增风险" : "保持均衡，等待更清晰的方向";

  return (
    <main className="page-shell today-page" id="main-content">
      <header className="page-heading decision-heading">
        <div><p className="eyebrow">TODAY · {screening.session}</p><h1>先看结论，<br />再看证据。</h1><p className="lede">把市场状态、候选股票和持仓风险压缩成今天真正需要处理的几件事。</p></div>
        <div className="session-stamp"><span>研究快照</span><strong>{status.latest_session}</strong><small>{status.mode === "demo" ? "离线演示 · 可完整操作" : "免费网络数据"}</small></div>
      </header>

      <DataStatusBanner status={status} />

      <section className="priority-section regime-section" aria-labelledby="market-heading">
        <div className="section-heading"><div><p className="section-kicker">01 · MARKET</p><h2 id="market-heading">市场环境</h2></div><p>{regimeCopy}</p></div>
        <div className="regime-card">
          <RegimeGauge score={market.regime.score} label={market.regime.label} />
          <div className="metric-grid market-metrics">
            <MetricTile label="SPY" value={market.indices.SPY.toFixed(2)} detail="标普 500" />
            <MetricTile label="QQQ" value={market.indices.QQQ.toFixed(2)} detail="纳斯达克 100" />
            <MetricTile label="VIX" value={market.indices.VIX.toFixed(1)} detail="波动率指数" tone={market.indices.VIX < 20 ? "positive" : "negative"} />
            <MetricTile label="市场宽度" value={`${Math.round(market.breadth * 100)}%`} detail="站上 MA200" />
          </div>
        </div>
      </section>

      <section className="priority-section" aria-labelledby="actions-heading">
        <div className="section-heading"><div><p className="section-kicker">02 · ACTIONS</p><h2 id="actions-heading">今日动作</h2></div><p>当前是研究建议，不会触发真实交易。</p></div>
        <div className="action-strip">
          <article><span className="action-tag action-add">ADD</span><strong>关注前 20 名候选</strong><p>只有通过流动性、历史长度与数据质量门槛的股票才会进入。</p></article>
          <article><span className="action-tag action-retain">RETAIN</span><strong>保留排名前 30 的持仓</strong><p>减少不必要换手，同时保持每个行业不超过 25%。</p></article>
          <article><span className="action-tag action-review">REVIEW</span><strong>复核低排名与集中风险</strong><p>先理解退出原因，再决定是否调整自己的仓位。</p></article>
        </div>
      </section>

      <section className="priority-section" aria-labelledby="candidates-heading">
        <div className="section-heading"><div><p className="section-kicker">03 · SCREEN</p><h2 id="candidates-heading">优先候选</h2></div><AppLink className="text-link" to="/screening">查看完整筛选 <span aria-hidden="true">→</span></AppLink></div>
        <div className="candidate-list">
          {candidates.map((row) => (
            <AppLink className="candidate-row" to={`/stocks/${row.ticker}`} key={row.ticker} label={`${row.ticker} 股票详情`}>
              <span className="rank-number">{String(row.rank).padStart(2, "0")}</span>
              <span className="candidate-identity"><strong>{row.ticker}</strong><small>{row.sector}</small></span>
              <span className="candidate-reasons">{row.positive_drivers.join(" · ")}</span>
              <span className="candidate-score">{Math.round(row.total_score)}<small>总分</small></span>
            </AppLink>
          ))}
        </div>
      </section>

      <RealtimeMonitor
        rows={monitoringRows}
        quotes={realtime.quotes}
        alerts={realtime.alerts}
        connectionState={realtime.connectionState}
        session={screening.session}
      />

      <section className="priority-section compact-decision-grid">
        <article className="editorial-card"><p className="section-kicker">05 · PORTFOLIO</p><h2>组合风险</h2><p>导入真实持仓后，系统会计算集中度、相关性、Beta、最大回撤和每只股票的风险贡献。</p><AppLink className="text-link" to="/portfolio">分析我的持仓 →</AppLink></article>
        <article className="editorial-card"><p className="section-kicker">06 · RESEARCH</p><h2>最近研究</h2><p>价格基线回测采用月末信号、下一交易日开盘成交和单边 15 bps 成本，研究记录不可篡改。</p><AppLink className="text-link" to="/research">打开研究工作台 →</AppLink></article>
      </section>
    </main>
  );
}
