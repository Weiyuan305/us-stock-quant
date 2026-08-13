import { useCallback } from "react";
import type { TodayAction } from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";
import { AppLink } from "../../app/App";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { DataStatusBanner } from "../../components/DataStatusBanner";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { MetricTile } from "../../components/MetricTile";
import { RegimeGauge } from "../../components/RegimeGauge";
import { RealtimeMonitor } from "./RealtimeMonitor";

const actionOrder: TodayAction["action"][] = ["review", "retain", "add", "cash"];
const actionLabel: Record<TodayAction["action"], string> = {
  review: "需要复核",
  retain: "继续保留",
  add: "新增候选",
  cash: "保留现金",
};

function selectedActions(actions: TodayAction[]): TodayAction[] {
  return actionOrder.flatMap((action) =>
    actions.filter((item) => item.action === action).slice(0, 2),
  );
}

function actionExplanation(action: TodayAction): string {
  if (action.action === "review") return "未进入受约束目标组合，需要复核排名、行业集中度和继续持有的理由。";
  if (action.action === "retain") return "当前排名与行业约束仍满足目标组合条件，避免没有证据的换手。";
  if (action.action === "add") return "当前排名与行业约束满足目标组合候选条件，仍需由你决定是否调整。";
  return "候选数量或行业约束没有填满目标组合，研究方案保留现金空间。";
}

function percentage(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export function TodayPage() {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.todayDecision(signal), [api]);
  const remote = useRemote(load, [load]);
  const monitoringRows = remote.data?.screening.rows.filter(
    (row) => row.status === "candidate",
  ) ?? [];
  const realtime = useQuotes(monitoringRows.map((row) => row.ticker));

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在准备今日决策" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  const { status, market, screening, portfolio, portfolio_summary: portfolioSummary } = remote.data;
  const candidates = screening.rows.filter((row) => row.status === "candidate").slice(0, 5);
  const actions = selectedActions(remote.data.actions);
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
        {portfolio ? (
          <div className="action-strip decision-actions">
            {actions.map((item) => (
              <article key={`${item.action}-${item.ticker}`}>
                <span className={`action-tag action-${item.action}`}>{actionLabel[item.action]}</span>
                <strong>{item.ticker}</strong>
                <div className="action-evidence">
                  <span>{item.current_holding ? "当前持仓" : "非当前持仓"}</span>
                  {item.rank !== null ? <span>排名 #{item.rank}</span> : null}
                  {item.score !== null ? <span>总分 {Math.round(item.score)}</span> : null}
                  {item.target_weight !== null ? <span>目标权重 {percentage(item.target_weight)}</span> : null}
                </div>
                <p>{actionExplanation(item)}</p>
              </article>
            ))}
          </div>
        ) : (
          <div className="today-empty-action">
            <div><strong>尚未导入真实持仓</strong><p>系统不会用通用模板冒充个性化建议。导入持仓后，这里会显示真实的保留、复核和新增候选。</p></div>
            <AppLink className="secondary-button" to="/portfolio" label="导入我的持仓">导入我的持仓</AppLink>
          </div>
        )}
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
        <article className="editorial-card"><p className="section-kicker">05 · PORTFOLIO</p><h2>组合风险</h2>{portfolioSummary ? <p>当前 {portfolioSummary.position_count} 只持仓 · 集中度 {percentage(portfolioSummary.position_concentration)} · Beta {portfolioSummary.beta.toFixed(2)} · 年化波动 {percentage(portfolioSummary.volatility)} · 最大回撤 {percentage(portfolioSummary.maximum_drawdown)}。</p> : <p>尚无真实持仓，因此不生成虚构风险指标。</p>}<AppLink className="text-link" to="/portfolio">分析我的持仓 →</AppLink></article>
        <article className="editorial-card"><p className="section-kicker">06 · RESEARCH</p><h2>最近研究</h2><p>价格基线回测采用月末信号、下一交易日开盘成交和单边 15 bps 成本，研究记录不可篡改。</p><AppLink className="text-link" to="/research">打开研究工作台 →</AppLink></article>
      </section>
    </main>
  );
}
