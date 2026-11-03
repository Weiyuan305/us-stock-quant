import { useCallback, useState } from "react";
import type { TodayAction, TodayDecision } from "../../api/contracts";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { AppLink } from "../../app/App";
import { useApi } from "../../app/ApiProvider";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { AuthorityStatusBanner } from "../../components/AuthorityStatusBanner";
import { MetricTile } from "../../components/MetricTile";
import { RegimeGauge } from "../../components/RegimeGauge";
import { RealtimeMonitor } from "./RealtimeMonitor";
import {
  hasAccountRemediation,
  hasResearchRemediation,
  readinessReasonLabel,
} from "../readiness/presentation";

const actionLabel: Record<TodayAction["action"], string> = {
  exit: "退出持仓",
  reduce: "降低仓位",
  increase: "增加仓位",
  hold: "保持仓位",
  initiate: "新建仓位",
  review: "专项复核",
};

const currency = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const shares = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 });

function precisePercentage(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function tradeCommand(action: TodayAction): string {
  if (action.executable_shares !== null && action.executable_notional !== null) {
    if (action.executable_side === "hold" || action.executable_shares === 0) return "无需调整";
    return `${action.executable_side === "buy" ? "买入" : "卖出"} ${shares.format(Math.abs(action.executable_shares))} 股 · 约 ${currency.format(Math.abs(action.executable_notional))}`;
  }
  if (action.research_target_shares !== null) {
    return `研究目标持仓 ${shares.format(action.research_target_shares)} 股 · 暂不可执行`;
  }
  return action.action === "review" ? "保持当前仓位 · 等待证据复核" : "研究目标待定";
}

function decisionHref(decisionId: string, ticker: string, executionPlanId: string | null): string {
  const plan = executionPlanId ? `&execution_plan=${encodeURIComponent(executionPlanId)}` : "";
  return `/stocks/${encodeURIComponent(ticker)}?decision=${encodeURIComponent(decisionId)}${plan}`;
}

function capitalMaturity(state: NonNullable<TodayDecision["capital_evidence"]>["state"]): string {
  if (state === "capital_reference_ready") return "资本验证完成";
  if (state === "shadow_observing") return "影子观察中";
  if (state === "historically_qualified") return "历史验证通过，等待后续观察";
  return state === "blocked" ? "资本验证未通过" : "资本成熟度尚未建立";
}

function capitalMaturityDetail(evidence: NonNullable<TodayDecision["capital_evidence"]>): string {
  if (evidence.state === "capital_reference_ready") {
    return "资本证据已达到参考阶段；是否可执行仍以本页就绪校验和账户执行配置为准。";
  }
  if (evidence.limitations.includes("capital_evidence_missing")) {
    return "尚未生成资本成熟度证据，请到策略研究运行固定 Judge；这不会被冒充为已验证收益。";
  }
  if (evidence.state === "historically_qualified" || evidence.state === "shadow_observing") {
    return "历史验证已有记录，仍需完成影子观察与固定门槛；这不会被提前包装成实盘资格。";
  }
  return "固定 Judge 已记录未通过项，请在策略研究查看逐项证据；研究目标不会被包装成买卖订单。";
}

function ActionCard({ action, decisionId, executionPlanId, actionable, referenceStrategy }: {
  action: TodayAction;
  decisionId: string;
  executionPlanId: string | null;
  actionable: boolean;
  referenceStrategy: boolean;
}) {
  const coverage = action.coverage === null ? "覆盖待确认" : `因子覆盖 ${precisePercentage(action.coverage)}`;
  return (
    <AppLink
      className={`today-company-action action-${action.action}`}
      to={decisionHref(decisionId, action.ticker, executionPlanId)}
      label={`查看 ${action.ticker} 完整决策`}
    >
      <div className="today-action-kind"><strong>{actionLabel[action.action]}</strong><small>{actionable ? "手动执行建议" : "研究目标"}</small></div>
      <div className="today-action-identity"><strong>{action.ticker}</strong><span>{action.company_name} · {action.current_holding ? "当前持仓" : "候选公司"}</span></div>
      <div className="today-action-command"><strong>{tradeCommand(action)}</strong><p>{action.reason}</p></div>
      <div className="today-action-weights"><span>当前 → 目标</span><strong>{precisePercentage(action.current_weight ?? 0)} → {action.target_weight === null ? "待定" : precisePercentage(action.target_weight)}</strong><small>{coverage}</small></div>
      <span className="today-action-open">查看完整决策 →</span>
      <div className="today-action-evidence">
        <span><i />{referenceStrategy ? "参考基线 已绑定" : "正式策略 已绑定"}</span>
        <span><i />LIVE {action.price_session}</span>
        <span className={action.evidence.news_state === "available" ? "" : "is-limited"}>新闻 {action.evidence.news_state === "available" ? "可用" : "需复核"}</span>
        <span>AI 仅解释</span>
      </div>
      {action.executable_side === "buy" ? <div className="today-action-risk" aria-label={`${action.ticker} 风险仓位证据`}>
        <span>参考价 {action.current_price === null ? "不可用" : currency.format(action.current_price)}</span>
        <span>风险退出 {action.risk_exit === null ? "不可用" : currency.format(action.risk_exit)}</span>
        <span>计划最大亏损 {action.planned_max_loss === null ? "不可用" : currency.format(action.planned_max_loss)}</span>
        <span>风险预算 {action.risk_budget === null ? "不可用" : currency.format(action.risk_budget)}</span>
        <span>Kelly 上限 {action.kelly_cap === null ? "未成熟" : precisePercentage(action.kelly_cap)}</span>
      </div> : null}
    </AppLink>
  );
}

export function TodayPage() {
  const [holdsOpen, setHoldsOpen] = useState(false);
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.todayDecision(signal), [api]);
  const loadAuthority = useCallback((signal: AbortSignal) => api.dataAuthorityStatus(signal), [api]);
  const remote = useRemote(load, [load]);
  const authority = useRemote(loadAuthority, [loadAuthority]);
  const monitoringRows = remote.data?.screening.rows.filter((row) => row.status === "candidate") ?? [];
  const realtime = useQuotes(monitoringRows.map((row) => row.ticker));

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在准备今日决策" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;

  const { status, market, screening, portfolio, portfolio_summary: portfolioSummary } = remote.data;
  const { decision_id: decisionId, capital_evidence: capitalEvidence, rebalance } = remote.data;
  const { decision_readiness: readiness, execution_plan_id: executionPlanId } = remote.data;
  const referenceStrategy = readiness.reason_codes.includes("reference_strategy_only");
  const candidates = screening.rows.filter((row) => row.status === "candidate").slice(0, 5);
  const actions = remote.data.actions;
  const holds = remote.data.holds;
  const regimeCopy = market.regime.label === "risk_on"
    ? "环境支持承担经过约束的股票风险"
    : market.regime.label === "risk_off"
      ? "优先保护资金，降低新增风险"
      : "保持均衡，等待更清晰的方向";
  const capitalReady = capitalEvidence?.state === "capital_reference_ready";
  const actionable = readiness.state === "manual_actionable"
    && remote.data.account_authority !== null
    && remote.data.account_authority.account_snapshot_id !== null
    && remote.data.account_authority.execution_profile_id !== null
    && executionPlanId !== null;
  const executableBuys = actions
    .filter((item) => item.executable_side === "buy")
    .reduce((sum, item) => sum + Math.abs(item.executable_notional ?? 0), 0);
  const executableSells = actions
    .filter((item) => item.executable_side === "sell")
    .reduce((sum, item) => sum + Math.abs(item.executable_notional ?? 0), 0);
  const readinessReasons = readiness.reason_codes.map(readinessReasonLabel);

  return (
    <main className="page-shell today-page" id="main-content">
      <header className="page-heading decision-heading today-company-heading">
        <div>
          <p className="eyebrow">TODAY · {screening.session}</p>
          <h1>今天优先处理<br />{actions.length} 家公司。</h1>
          <p className="lede">需要买卖和专项复核的公司置顶。稳定持有折叠在下方，不让真正的动作被“无需处理”淹没。</p>
        </div>
        <div className="session-stamp"><span>决策快照</span><strong>{status.latest_session}</strong><small>仅真实数据 · 不自动下单</small></div>
      </header>

      {authority.data ? <AuthorityStatusBanner status={authority.data} /> : authority.error ? (
        <aside className="data-status status-provider_unavailable" role="alert">
          <span className="status-glyph" aria-hidden="true">!</span>
          <div><strong>正式数据状态读取失败</strong><p>今日决策仍保持当前快照，不会切换到演示数据。</p></div>
        </aside>
      ) : null}

      <section className={`today-readiness ${actionable ? "is-ready" : "is-research"}`} aria-label="决策可执行性">
        <div>
          <span>{actionable ? "MANUAL ACTIONABLE" : readiness.state === "unavailable" ? "UNAVAILABLE" : "RESEARCH ONLY"}</span>
          <strong>{actionable ? "已具备可追溯的手动执行建议" : "当前只展示研究目标，不冒充可执行订单"}</strong>
          <p>{actionable
            ? "股数和美元金额同时绑定账户估值快照、执行配置、价格快照与就绪校验。"
            : `阻断项：${readinessReasons.join("；") || "当前证据不足"}${readiness.missing_factor_groups.length ? `；缺失因子：${readiness.missing_factor_groups.join("、")}` : ""}`}</p>
          {!actionable && (hasAccountRemediation(readiness.reason_codes) || hasResearchRemediation(readiness.reason_codes)) ? (
            <div className="today-readiness-actions">
              {hasAccountRemediation(readiness.reason_codes) ? <AppLink className="text-link" to="/portfolio" label="补齐账户与执行配置">补齐账户与执行配置 →</AppLink> : null}
              {hasResearchRemediation(readiness.reason_codes) ? <AppLink className="text-link" to="/research" label="查看正式回测与验证">查看正式回测与验证 →</AppLink> : null}
            </div>
          ) : null}
        </div>
        <code>{readiness.checksum.slice(0, 12)}</code>
      </section>

      {capitalEvidence ? (
        <section className={`today-capital-boundary ${capitalReady ? "is-ready" : "is-blocked"}`} aria-label="资本参考边界">
          <div>
            <strong>{capitalMaturity(capitalEvidence.state)}</strong>
            <p>{capitalMaturityDetail(capitalEvidence)}</p>
            <small>四分之一 Kelly 仓位上限：{capitalEvidence.kelly_cap === null ? "证据未成熟，不生成精确买入股数" : precisePercentage(capitalEvidence.kelly_cap)}</small>
          </div>
          <AppLink className="text-link" to="/research">查看固定 Judge 与资本证据 →</AppLink>
        </section>
      ) : null}

      {decisionId && portfolio && rebalance ? (
        <>
          <section className="today-company-summary" aria-label="调仓计算摘要">
            <div><span>今日调整</span><strong>{actions.filter((item) => item.side !== "hold").length} 笔 · {actions.filter((item) => item.side === "hold").length} 项复核</strong><small>{actionable ? "现金约束后的手动建议" : "研究目标 · 不可直接执行"}</small></div>
            <div><span>{actionable ? "可执行卖出" : "研究卖出需求"}</span><strong className="negative-value">{currency.format(actionable ? executableSells : rebalance.recommended_sell_value)}</strong></div>
            <div><span>{actionable ? "可执行买入" : "研究买入需求"}</span><strong className="positive-value">{currency.format(actionable ? executableBuys : rebalance.recommended_buy_value)}</strong></div>
            <div><span>{actionable ? "研究估算现金" : "研究模型现金"}</span><strong>{currency.format(rebalance.projected_cash_after)}</strong></div>
            <div><span>账户总资产</span><strong>{currency.format(rebalance.account_value)}</strong></div>
          </section>

          <section className="priority-section today-actions-first" aria-labelledby="actions-heading">
            <div className="section-heading"><div><p className="section-kicker">ACTION REQUIRED</p><h2 id="actions-heading">需要动作与复核</h2></div><p>由风险紧急度、动作时效和证据状态排序</p></div>
            <div className="today-company-actions">{actions.map((item) => <ActionCard action={item} decisionId={decisionId} executionPlanId={executionPlanId} actionable={actionable} referenceStrategy={referenceStrategy} key={item.ticker} />)}</div>
            <div className="rebalance-model"><span>组合约束</span><strong>{rebalance.target_position_count} 只目标组合 · 每只上限 {precisePercentage(rebalance.target_position_weight)}</strong><small>单行业最多 {rebalance.sector_position_limit} 只 · {rebalance.fractional_shares ? "允许碎股" : "仅整股"} · 调仓容差 {precisePercentage(rebalance.weight_tolerance)}</small></div>
          </section>
        </>
      ) : (
        <section className="priority-section" aria-labelledby="actions-heading">
          <div className="section-heading"><div><p className="section-kicker">ACTION REQUIRED</p><h2 id="actions-heading">需要动作与复核</h2></div></div>
          <div className="today-empty-action"><div><strong>尚未生成个人正式决策</strong><p>系统不会用通用模板或演示数据冒充个性化结论。导入真实持仓并完成正式策略计算后才会显示股数和金额。</p></div><AppLink className="secondary-button" to="/portfolio" label="导入我的持仓">导入我的持仓</AppLink></div>
        </section>
      )}

      {decisionId && holds.length ? (
        <section className="today-holds-section" aria-labelledby="holds-heading">
          <div className="section-heading"><div><p className="section-kicker">NO ACTION</p><h2 id="holds-heading">继续持有</h2></div><p>默认折叠，仍可追溯同一条已持久化决策</p></div>
          <button className="today-holds-toggle" type="button" aria-expanded={holdsOpen} onClick={() => setHoldsOpen((value) => !value)} aria-label={holdsOpen ? "收起继续持有公司" : "展开继续持有公司"}>
            <strong>{holds.length} 家公司今天无需调整</strong><span>{holdsOpen ? "收起" : "展开查看"}</span>
          </button>
          {holdsOpen ? <div className="today-hold-list">{holds.map((item) => <AppLink className="today-hold-row" to={decisionHref(decisionId, item.ticker, executionPlanId)} label={`查看 ${item.ticker} 完整决策`} key={item.ticker}><strong>{item.ticker}</strong><p>{item.reason}</p><span>{shares.format(item.current_shares ?? 0)} 股</span><em>查看详情 →</em></AppLink>)}</div> : null}
        </section>
      ) : null}

      <section className="priority-section regime-section" aria-labelledby="market-heading">
        <div className="section-heading"><div><p className="section-kicker">MARKET CONTEXT</p><h2 id="market-heading">市场环境</h2></div><p>{regimeCopy}</p></div>
        <div className="regime-card"><RegimeGauge score={market.regime.score} label={market.regime.label} /><div className="metric-grid market-metrics"><MetricTile label="SPY" value={market.indices.SPY.toFixed(2)} detail="标普 500" /><MetricTile label="QQQ" value={market.indices.QQQ.toFixed(2)} detail="纳斯达克 100" /><MetricTile label="SPY RV20" value={`${(market.indices.SPY_RV20 * 100).toFixed(1)}%`} detail={`近 252 日第 ${Math.round(market.indices.SPY_RV20_PERCENTILE * 100)} 百分位`} tone={market.indices.SPY_RV20_PERCENTILE < 0.75 ? "positive" : "negative"} /><MetricTile label="市场宽度" value={`${Math.round(market.breadth * 100)}%`} detail="站上 MA200" /></div></div>
      </section>

      <section className="priority-section" aria-labelledby="candidates-heading">
        <div className="section-heading"><div><p className="section-kicker">SCREENING CONTEXT</p><h2 id="candidates-heading">优先候选</h2></div><AppLink className="text-link" to="/screening">查看完整筛选 <span aria-hidden="true">→</span></AppLink></div>
        <div className="candidate-list">{candidates.map((row) => <AppLink className="candidate-row" to={`/stocks/${row.ticker}`} key={row.ticker} label={`${row.ticker} 股票详情`}><span className="rank-number">{String(row.rank).padStart(2, "0")}</span><span className="candidate-identity"><strong>{row.ticker}</strong><small>{row.sector}</small></span><span className="candidate-reasons">{row.positive_drivers.join(" · ")}</span><span className="candidate-score">{Math.round(row.total_score)}<small>总分</small></span></AppLink>)}</div>
      </section>

      <RealtimeMonitor rows={monitoringRows} quotes={realtime.quotes} alerts={realtime.alerts} connectionState={realtime.connectionState} session={screening.session} />

      <section className="priority-section compact-decision-grid">
        <article className="editorial-card"><p className="section-kicker">PORTFOLIO</p><h2>组合风险</h2>{portfolioSummary ? <p>当前 {portfolioSummary.position_count} 只持仓{portfolioSummary.position_concentration === null ? "" : ` · 集中度 ${precisePercentage(portfolioSummary.position_concentration)}`}{portfolioSummary.beta === null ? "" : ` · Beta ${portfolioSummary.beta.toFixed(2)}`}{portfolioSummary.maximum_drawdown === null ? "" : ` · 最大回撤 ${precisePercentage(portfolioSummary.maximum_drawdown)}`}。</p> : <p>尚无真实持仓，因此不生成虚构风险指标。</p>}<AppLink className="text-link" to="/portfolio">分析我的持仓 →</AppLink></article>
        <article className="editorial-card"><p className="section-kicker">SINGLE SOURCE OF TRUTH</p><h2>总览与详情不分别计算</h2><p>公司卡片与详情页读取同一个决策 ID、同一个 LIVE 快照和同一组组合约束。AI 与新闻不能产生第二套动作。</p><AppLink className="text-link" to="/research">查看研究证据 →</AppLink></article>
      </section>
    </main>
  );
}
