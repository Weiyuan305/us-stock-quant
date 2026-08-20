import { useCallback, useState } from "react";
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

const actionLabel: Record<TodayAction["action"], string> = {
  exit: "退出持仓",
  reduce: "降低仓位",
  increase: "增加仓位",
  hold: "保持仓位",
  initiate: "新建仓位",
  review: "专项复核",
  cash: "保留现金",
};

function selectedActions(actions: TodayAction[], expanded: boolean): TodayAction[] {
  if (expanded) return actions;
  const existing = actions.filter((item) => item.current_holding || item.action === "cash");
  const newPositions = actions.filter((item) => item.action === "initiate").slice(0, 2);
  return [...existing, ...newPositions];
}

const currency = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const shares = new Intl.NumberFormat("zh-CN", {
  maximumFractionDigits: 4,
});

function tradeInstruction(action: TodayAction): string {
  if (action.side === "cash") return "保留现金";
  if (action.side === "hold") return "无需调整";
  return `${action.side === "buy" ? "买入" : "卖出"} ${shares.format(Math.abs(action.share_delta ?? 0))} 股`;
}

function percentage(value: number): string {
  return `${Math.round(value * 100)}%`;
}

function precisePercentage(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function overlayReason(code: string): string {
  return {
    low_factor_coverage: "因子覆盖不足",
    value_data_missing: "估值证据不足",
    history_insufficient: "历史行情不足",
  }[code] ?? code;
}

function OverlayEvidence({ action }: { action: TodayAction }) {
  if (action.analysis_origin !== "holding_overlay") return null;
  const rank = action.shadow_rank === null || action.shadow_rank === undefined
    ? "专项排名待定"
    : `专项排名 #${action.shadow_rank}`;
  return (
    <div className="overlay-action-evidence">
      <strong>持仓专项分析</strong>
      <span>
        因子覆盖 {action.factor_coverage == null ? "待定" : precisePercentage(action.factor_coverage)} · {rank}
        {action.shadow_score == null ? "" : ` · 专项分 ${action.shadow_score.toFixed(1)}`}
      </span>
      {action.reference_session ? (
        <time dateTime={action.reference_session}>数据截至 {action.reference_session}</time>
      ) : null}
      {(action.reason_codes ?? []).length ? (
        <span>复核原因：{(action.reason_codes ?? []).map(overlayReason).join(" · ")}</span>
      ) : null}
      {action.news_evidence_state === "unavailable" ? (
        <span>新闻证据暂不可用</span>
      ) : (action.news_evidence ?? []).length ? (
        <div className="overlay-news-evidence">
          {(action.news_evidence ?? []).map((item) => (
            <span key={item.id}>{item.title}</span>
          ))}
          <AppLink className="text-link" to={`/news?symbol=${encodeURIComponent(action.ticker)}`}>
            查看 {action.ticker} 持仓新闻 →
          </AppLink>
        </div>
      ) : (
        <span>暂未发现近期相关事件</span>
      )}
    </div>
  );
}

export function TodayPage() {
  const [expandedActions, setExpandedActions] = useState(false);
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.todayDecision(signal), [api]);
  const remote = useRemote(load, [load]);
  const strategyVersionId = remote.data?.strategy_version_id ?? null;
  const loadCapital = useCallback(
    (signal: AbortSignal) => strategyVersionId
      ? api.capitalReadiness(strategyVersionId, signal)
      : Promise.resolve(null),
    [api, strategyVersionId],
  );
  const capital = useRemote(loadCapital, [loadCapital]);
  const monitoringRows = remote.data?.screening.rows.filter(
    (row) => row.status === "candidate",
  ) ?? [];
  const realtime = useQuotes(monitoringRows.map((row) => row.ticker));

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在准备今日决策" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  const { status, market, screening, portfolio, portfolio_summary: portfolioSummary } = remote.data;
  const candidates = screening.rows.filter((row) => row.status === "candidate").slice(0, 5);
  const actions = selectedActions(remote.data.actions, expandedActions);
  const hiddenActionCount = remote.data.actions.length - actions.length;
  const rebalance = remote.data.rebalance;
  const regimeCopy = market.regime.label === "risk_on" ? "环境支持承担经过约束的股票风险" : market.regime.label === "risk_off" ? "优先保护资金，降低新增风险" : "保持均衡，等待更清晰的方向";

  return (
    <main className="page-shell today-page" id="main-content">
      <header className="page-heading decision-heading">
        <div><p className="eyebrow">TODAY · {screening.session}</p><h1>先看结论，<br />再看证据。</h1><p className="lede">把市场状态、候选股票和持仓风险压缩成今天真正需要处理的几件事。</p></div>
        <div className="session-stamp"><span>决策快照</span><strong>{status.latest_session}</strong><small>{status.mode === "demo" ? "离线演示 · 可完整操作" : "免费网络数据"}</small></div>
      </header>

      <DataStatusBanner status={status} />

      {strategyVersionId ? (
        <section
          className={`today-capital-boundary ${capital.data?.ready ? "is-ready" : "is-blocked"}`}
          aria-label="资本参考边界"
        >
          <div>
            <strong>
              {capital.loading
                ? "正在核对资本参考证据"
                : capital.error
                  ? "资本参考证据暂时无法读取"
                  : capital.data?.ready
                    ? "资本参考证据已通过"
                    : "尚未达到资本参考就绪"}
            </strong>
            <p>
              {capital.data?.ready
                ? "今日股数与金额可作为人工决策参考，但仍不是收益保证或下单授权。"
                : "下方股数与金额只是基于当前真实持仓和正式研究策略的计划草案，不应直接照单交易。"}
            </p>
          </div>
          <AppLink className="text-link" to="/research">查看 Qlib、DSR/PBO、成交校准与影子观察 →</AppLink>
        </section>
      ) : null}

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
        <div className="section-heading"><div><p className="section-kicker">02 · ACTIONS</p><h2 id="actions-heading">今日动作</h2></div><p>系统给出股数与金额，但不会自动提交订单；最终操作由你确认。</p></div>
        {portfolio && rebalance ? (
          <div className="rebalance-plan">
            <div className="rebalance-summary" aria-label="调仓计算摘要">
              <div><span>账户总资产</span><strong>{currency.format(rebalance.account_value)}</strong></div>
              <div><span>持仓市值</span><strong>{currency.format(rebalance.holdings_value)}</strong></div>
              <div><span>可用现金</span><strong>{rebalance.cash_balance_usd === null ? "未填写" : currency.format(rebalance.cash_balance_usd)}</strong></div>
              <div><span>建议卖出</span><strong className="negative-value">{currency.format(rebalance.recommended_sell_value)}</strong></div>
              <div><span>建议买入</span><strong className="positive-value">{currency.format(rebalance.recommended_buy_value)}</strong></div>
              <div><span>调仓后预计现金</span><strong>{currency.format(rebalance.projected_cash_after)}</strong></div>
            </div>
            <div className="rebalance-model"><span>目标模型</span><strong>{rebalance.target_position_count} 只等权 · 每只 {precisePercentage(rebalance.target_position_weight)}</strong><small>单行业最多 {rebalance.sector_position_limit} 只 · {rebalance.fractional_shares ? "按碎股计算" : "仅整股"} · 误差不超过 {precisePercentage(rebalance.weight_tolerance).replace("%", " 个百分点")}不调整</small></div>
            <p className="rebalance-basis">{rebalance.balance_basis === "provided_cash" ? "已计入你填写的可用现金；账户总资产等于持仓市值加可用现金。" : "现金未填写，当前按持仓市值计算。"} 基于 {rebalance.price_session} 最新有效复权收盘价计算；金额未计佣金与滑点，下单前请按实时价格复核。</p>
            <div className="rebalance-list">
              {actions.map((item) => (
                <article className={`rebalance-action action-${item.action}`} key={`${item.action}-${item.ticker}`}>
                  <div className="rebalance-action-heading">
                    <div><span className="action-tag">{actionLabel[item.action]}</span><strong>{item.ticker}</strong><small>{item.sector ?? "现金"}</small></div>
                    {item.rank !== null ? <div className="action-rank"><span>排名</span><strong>#{item.rank}</strong><small>总分 {Math.round(item.score ?? 0)}</small></div> : null}
                  </div>
                  {item.side === "cash" ? (
                    <div className="trade-command"><strong>保留现金</strong><span>{currency.format(item.target_value ?? 0)}</span></div>
                  ) : item.action === "review" || item.target_weight === null ? (
                    <>
                      <div className="trade-command review-command"><strong>保留当前仓位，专项复核</strong><span>不生成买卖金额</span></div>
                      <div className="action-metrics">
                        <span>现有 {shares.format(item.current_shares ?? 0)} 股 · {currency.format(item.current_value ?? 0)}</span>
                        {item.unrealized_return !== null ? <span className={item.unrealized_return >= 0 ? "positive-value" : "negative-value"}>{item.unrealized_return >= 0 ? "浮盈" : "浮亏"} {precisePercentage(Math.abs(item.unrealized_return))}</span> : null}
                        {item.risk_share !== null ? <span>风险贡献 {precisePercentage(item.risk_share)}</span> : null}
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="trade-command"><strong>{tradeInstruction(item)}</strong><span>{currency.format(Math.abs(item.dollar_delta ?? 0))}</span></div>
                      <div className="weight-transition"><span>当前 {precisePercentage(item.current_weight ?? 0)}</span><strong>{precisePercentage(item.current_weight ?? 0)} → {precisePercentage(item.target_weight)}</strong><span>目标权重 {precisePercentage(item.target_weight)}</span></div>
                      <div className="action-metrics">
                        <span>现有 {shares.format(item.current_shares ?? 0)} 股 · {currency.format(item.current_value ?? 0)}</span>
                        <span>目标 {shares.format(item.target_shares ?? 0)} 股 · {currency.format(item.target_value ?? 0)}</span>
                        {item.unrealized_return !== null ? <span className={item.unrealized_return >= 0 ? "positive-value" : "negative-value"}>{item.unrealized_return >= 0 ? "浮盈" : "浮亏"} {precisePercentage(Math.abs(item.unrealized_return))}</span> : null}
                        {item.risk_share !== null ? <span>风险贡献 {precisePercentage(item.risk_share)}</span> : null}
                      </div>
                    </>
                  )}
                  <p>{item.reason}</p>
                  <OverlayEvidence action={item} />
                  {item.positive_drivers.length > 0 || item.risk_driver ? <div className="action-drivers"><span>{item.positive_drivers.join(" · ")}</span>{item.risk_driver ? <span>主要风险：{item.risk_driver}</span> : null}</div> : null}
                </article>
              ))}
            </div>
            {(remote.data.unavailable_positions ?? []).length ? (
              <div className="today-holding-pending" aria-label="等待持仓数据">
                {(remote.data.unavailable_positions ?? []).map((item) => (
                  <article key={item.ticker}>
                    <strong>{item.ticker} 正在准备持仓专项分析</strong>
                    <span>{item.sync_state} · {item.reason_code}</span>
                    <AppLink className="text-link" to="/portfolio">查看同步状态 →</AppLink>
                  </article>
                ))}
              </div>
            ) : null}
            {hiddenActionCount > 0 || expandedActions ? <button className="monitor-expand" type="button" onClick={() => setExpandedActions((value) => !value)}>{expandedActions ? "收起新增候选" : `查看完整调仓清单（另有 ${hiddenActionCount} 项）`}</button> : null}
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
