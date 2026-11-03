import { useCallback, useState } from "react";
import { ApiError } from "../../api/client";
import type { CompanyDecision, TodayAction } from "../../api/contracts";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { AppLink } from "../../app/App";
import { useApi } from "../../app/ApiProvider";
import { CandlestickChart } from "../../components/CandlestickChart";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { LiveQuote } from "../../components/LiveQuote";
import { ScoreBar } from "../../components/ScoreBar";
import { readinessReasonLabel } from "../readiness/presentation";

const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const shares = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 });
const actionLabels: Record<TodayAction["action"], string> = {
  exit: "退出持仓", reduce: "降低仓位", review: "专项复核",
  increase: "增加仓位", initiate: "新建仓位", hold: "保持仓位",
};
const factorReasonLabels = {
  price_below_minimum: "价格低于正式筛选下限",
  liquidity_below_minimum: "流动性低于正式筛选下限",
  insufficient_history: "历史交易日不足",
  low_coverage: "价格数据覆盖不足",
  blocked_price_data: "价格数据质量异常",
  low_factor_coverage: "因子覆盖不足",
} as const;

function percent(value: number | null): string {
  return value === null ? "待定" : `${(value * 100).toFixed(1)}%`;
}

function officialCommand(action: TodayAction): string {
  if (action.executable_shares !== null && action.executable_notional !== null) {
    if (action.executable_side === "hold" || action.executable_shares === 0) return "维持当前仓位";
    return `${action.executable_side === "buy" ? "买入" : "卖出"} ${shares.format(Math.abs(action.executable_shares))} 股 · 约 ${currency.format(Math.abs(action.executable_notional))}`;
  }
  return action.research_target_shares === null
    ? "研究目标待定 · 不生成执行金额"
    : `研究目标持仓 ${shares.format(action.research_target_shares)} 股 · 当前不可执行`;
}

function strategyEvidenceLabel(state: CompanyDecision["strategy_evidence"]["state"]): string {
  return state === "bound" ? "已绑定" : "尚未绑定";
}

function newsEvidenceLabel(state: CompanyDecision["news_evidence"]["state"]): string {
  return state === "available" ? "已绑定" : state === "partial" ? "部分可用" : "暂无匹配新闻";
}

function aiEvidenceLabel(state: CompanyDecision["ai_research_evidence"]["state"]): string {
  return state === "available" ? "已绑定" : state === "partial" ? "部分可用" : "暂无对应报告";
}

function capitalEvidenceLabel(state: CompanyDecision["strategy_evidence"]["capital_evidence_state"]): string {
  if (state === "capital_reference_ready") return "已通过";
  if (state === "historically_qualified") return "历史验证通过";
  if (state === "shadow_observing") return "影子观察中";
  return state === "blocked" ? "未通过" : "尚未建立";
}

function requiredFactorGroups(decision: CompanyDecision): ReadonlySet<string> | null {
  const value = decision.decision_readiness?.authority.required_factor_groups;
  return Array.isArray(value) && value.every((item) => typeof item === "string")
    ? new Set(value)
    : null;
}

function hasReferenceStrategy(decision: CompanyDecision): boolean {
  return decision.decision_readiness?.reason_codes.includes("reference_strategy_only") ?? false;
}

function factorRole(required: ReadonlySet<string> | null, group: string, referenceStrategy = false): string | undefined {
  if (required === null) return undefined;
  return required.has(group) ? (referenceStrategy ? "参考基线因子" : "正式策略因子") : "当前策略未启用";
}

async function optionalOutsideUniverse<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && error.code === "not_found") return null;
    throw error;
  }
}

function OfficialDecision({ decision }: { decision: CompanyDecision }) {
  const action = decision.official_decision;
  if (!action || !decision.authority || !decision.portfolio_impact) {
    return (
      <section className="company-decision-unavailable" aria-label="个人正式决策">
        <p className="section-kicker">OFFICIAL DECISION</p>
        <h2>当前没有有效的个人正式动作</h2>
        <p>没有匹配当前 LIVE 快照、正式策略和真实持仓的已持久化决策，因此这里不会补写买卖股数或金额。</p>
        <AppLink className="text-link" to="/today">返回今日决策检查状态 →</AppLink>
      </section>
    );
  }
  const impact = decision.portfolio_impact;
  const referenceStrategy = hasReferenceStrategy(decision);
  const strategyAuthorityLabel = referenceStrategy ? "参考基线" : "正式策略";
  const rankLabel = action.overlay_state === "holding_overlay" ? "持仓扩展相对排名" : referenceStrategy ? "参考排名" : "正式排名";
  const factorReasons = action.factor_details?.reason_codes.map((code) => factorReasonLabels[code]) ?? [];
  const missingHistoricalFactors = action.factor_details == null && action.positive_drivers.length === 0 && action.risk_driver === null;
  const actionable = decision.decision_readiness?.state === "manual_actionable"
    && decision.execution_plan !== null
    && decision.execution_plan.account_snapshot_id !== null
    && decision.execution_plan.execution_profile_id !== null
    && action.executable_shares !== null
    && action.executable_notional !== null;
  return (
    <>
      <section className="company-authority-strip" aria-label="决策权威">
        <div><span>同一决策</span><strong>总览与详情共享决策 {decision.authority.decision_id}</strong></div>
        <div><span>{strategyAuthorityLabel}</span><strong>{decision.authority.strategy_version_id}</strong></div>
        <div><span>LIVE 快照</span><strong>{decision.authority.snapshot_id}</strong></div>
        <div><span>生成时间</span><time dateTime={decision.authority.generated_at}>{decision.authority.session}</time></div>
        <div><span>可执行性</span><strong>{actionable ? "手动可执行" : "仅研究"}</strong></div>
      </section>

      <section className={`company-official-decision action-${action.action}`} aria-labelledby="official-decision-heading">
        <div className="company-decision-main">
          <div className="company-decision-kicker"><span>{actionable ? "唯一手动执行建议" : "唯一研究结论"} · {actionLabels[action.action]}</span><small>{actionable ? "账户快照 + 执行配置 + 正式策略 + 硬风控" : referenceStrategy ? "参考基线已绑定，仅用于研究比较" : "未满足执行门槛，不生成订单"}</small></div>
          <h2 id="official-decision-heading">{officialCommand(action)}</h2>
          <strong className="company-share-transition">现有 {shares.format(action.current_shares ?? 0)} 股 → 研究目标 {action.research_target_shares === null ? "待定" : `${shares.format(action.research_target_shares)} 股`}</strong>
          <p>{action.reason}</p>
          <div className="company-position-transition">
            <div><span>当前市值</span><strong>{action.current_value === null ? "待定" : currency.format(action.current_value)}</strong><small>权重 {percent(action.current_weight)}</small></div>
            <div><span>{actionable ? "可执行调整" : "执行状态"}</span><strong>{actionable ? `${shares.format(Math.abs(action.executable_shares ?? 0))} 股` : "当前不可执行"}</strong><small>{actionable ? currency.format(Math.abs(action.executable_notional ?? 0)) : decision.decision_readiness?.reason_codes.map(readinessReasonLabel).join("；") || "缺少执行权威"}</small></div>
            <div><span>研究目标持仓</span><strong>{action.research_target_notional === null ? "待定" : currency.format(action.research_target_notional)}</strong><small>权重 {percent(action.target_weight)}</small></div>
            <div><span>风险退出参考</span><strong>{action.risk_exit === null ? "不可用" : currency.format(action.risk_exit)}</strong><small>仅作风险计算，不会自动提交止损单</small></div>
            <div><span>计划最大亏损</span><strong>{action.planned_max_loss === null ? "不可用" : currency.format(action.planned_max_loss)}</strong><small>预算 {action.risk_budget === null ? "不可用" : currency.format(action.risk_budget)} · Kelly {action.kelly_cap === null ? "未成熟" : percent(action.kelly_cap)}</small></div>
          </div>
        </div>
        <aside className="company-decision-side">
          <div><span>组合约束</span><strong>{impact.rebalance.target_position_count} 只目标组合 · 单行业最多 {impact.rebalance.sector_position_limit} 只</strong><p>{referenceStrategy ? "目标权重仅由参考基线及组合边界生成，不构成正式策略订单。" : "目标权重和金额只由正式模型及组合边界生成。"}</p></div>
          <div><span>失效条件</span><strong>快照、策略、持仓或资本证据变化</strong><p>任一权威输入改变后必须重新计算，不能沿用旧股数。</p></div>
          <div><span>执行边界</span><strong>{actionable ? "仅供手动确认" : "研究目标，不可作为订单"}</strong><p>{actionable ? "无券商连接、无自动订单；金额已按配置计入费用和现金缓冲。" : "先补齐页面列出的账户、回测、因子或执行配置，再生成精确数量。"}</p></div>
        </aside>
      </section>

      <section className="company-evidence-health" aria-label="证据状态">
        <div><span>{strategyAuthorityLabel}</span><strong>{strategyEvidenceLabel(decision.strategy_evidence.state)}</strong></div>
        <div><span>资本证据</span><strong>{capitalEvidenceLabel(decision.strategy_evidence.capital_evidence_state)}</strong></div>
        <div><span>新闻</span><strong>{newsEvidenceLabel(decision.news_evidence.state)}</strong></div>
        <div><span>AI 投研</span><strong>{aiEvidenceLabel(decision.ai_research_evidence.state)}</strong></div>
      </section>

      <section className="company-decision-explanation" aria-labelledby="decision-reasons-heading">
        <div className="section-heading"><div><p className="section-kicker">WHY THIS ACTION</p><h2 id="decision-reasons-heading">为什么是这个动作</h2></div><p>所有模块共享同一快照。下面只解释与质疑，不重新生成动作。</p></div>
        <div className="company-reason-grid">
          <article><span>支持证据</span><h3>{missingHistoricalFactors ? "该历史决策未保存因子分项" : action.positive_drivers.join(" · ") || "当前没有达到展示阈值的正向因子"}</h3><p>{rankLabel} #{action.rank ?? "—"} · 总分 {action.score?.toFixed(1) ?? "—"} · 覆盖 {percent(action.coverage)}</p></article>
          <article><span>主要约束</span><h3>{missingHistoricalFactors ? "需要基于当前权威输入重新生成" : (factorReasons.join(" · ") || action.risk_driver || "当前没有单项因子约束")}</h3><p>{missingHistoricalFactors ? "不会用当前数据回填或改写旧决策。" : "新闻与 AI 可以标记风险或触发重算，但不能覆盖正式股数。"}</p></article>
          <article className="is-official"><span>{referenceStrategy ? "唯一研究结论" : "唯一正式结论"}</span><h3>{officialCommand(action)}</h3><p>只有新的持久化决策可以改变本结论。</p></article>
          <article><span>其他观点边界</span><h3>AI 仅解释，不参与股数计算</h3><p>新闻、AI 和分析师观点不会形成另一套买入卖出结论。</p></article>
        </div>
      </section>

      <section className="company-portfolio-impact" aria-labelledby="portfolio-impact-heading">
        <div className="section-heading"><div><p className="section-kicker">PORTFOLIO IMPACT</p><h2 id="portfolio-impact-heading">组合影响</h2></div><p>动作对现金、集中度和换手的影响来自同一组合记录。</p></div>
        <div className="company-impact-grid">
          <div><span>可用现金</span><strong>{impact.portfolio_summary.cash_balance_usd === null ? "未填写" : currency.format(impact.portfolio_summary.cash_balance_usd)}</strong><small>执行后 {impact.rebalance.projected_cash_after === null ? "待定" : currency.format(impact.rebalance.projected_cash_after)}</small></div>
          <div><span>当前 → 目标权重</span><strong>{percent(impact.current_weight)} → {percent(impact.target_weight)}</strong></div>
          <div><span>组合集中度</span><strong>{percent(impact.portfolio_summary.position_concentration)}</strong><small>{impact.portfolio_summary.position_count} 只持仓</small></div>
          <div><span>预计换手</span><strong>{percent(impact.portfolio_summary.turnover)}</strong><small>不含自动执行</small></div>
        </div>
      </section>
    </>
  );
}

export function StockDetailPage({ ticker, decisionId = null, executionPlanId = null }: { ticker: string; decisionId?: string | null; executionPlanId?: string | null }) {
  const api = useApi();
  const [range, setRange] = useState("1y");
  const load = useCallback(async (signal: AbortSignal) => {
    const companyDecision = decisionId
      ? await api.companyDecision(decisionId, ticker, signal, executionPlanId)
      : await api.currentCompanyDecision(ticker, signal);
    if (!decisionId) {
      const [detail, barsResult, factors] = await Promise.all([
        api.stock(ticker, signal),
        api.stockBars(ticker, range, signal),
        api.stockFactors(ticker, signal),
      ]);
      return { detail, bars: barsResult.bars, factors, companyDecision };
    }
    const [detail, barsResult, factors] = await Promise.all([
      optionalOutsideUniverse(api.stock(ticker, signal)),
      optionalOutsideUniverse(api.stockBars(ticker, range, signal)),
      optionalOutsideUniverse(api.stockFactors(ticker, signal)),
    ]);
    return { detail, bars: barsResult?.bars ?? [], factors, companyDecision };
  }, [api, decisionId, executionPlanId, range, ticker]);
  const remote = useRemote(load, [load]);
  const realtime = useQuotes([ticker]);

  if (remote.loading) return <main className="page-shell"><LoadingState label={`正在读取 ${ticker}`} /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;
  const { detail, bars, factors, companyDecision } = remote.data;
  const companyName = decisionId ? companyDecision.company.name : detail?.name ?? companyDecision.company.name;
  const companySector = (decisionId ? companyDecision.company.sector : detail?.sector ?? companyDecision.company.sector) ?? "行业待确认";
  const evidenceSession = decisionId ? companyDecision.price_and_factors.session : detail?.session ?? companyDecision.price_and_factors.session;
  const evidencePrice = decisionId ? companyDecision.price_and_factors.price : detail?.price ?? companyDecision.price_and_factors.price;
  const factorEvidence = decisionId ? companyDecision.price_and_factors : factors ?? companyDecision.price_and_factors;
  const factorCoverage = decisionId ? companyDecision.price_and_factors.coverage : factors ? factors.factor_coverage : companyDecision.price_and_factors.coverage;
  const positiveDrivers = factorEvidence.positive_drivers;
  const riskDriver = factorEvidence.risk_driver;
  const decisionFactorDetails = companyDecision.price_and_factors.factor_details;
  const factorDetails = decisionId ? decisionFactorDetails : null;
  const formalFactorGroups = decisionId ? requiredFactorGroups(companyDecision) : null;
  const factorReasons = factorDetails?.reason_codes.map((code) => factorReasonLabels[code]) ?? [];
  const referenceStrategy = hasReferenceStrategy(companyDecision);
  const rankLabel = companyDecision.official_decision?.overlay_state === "holding_overlay"
    ? "持仓扩展相对排名"
    : referenceStrategy ? "参考排名" : "正式排名";
  const needsDecisionReview = companyDecision.official_decision?.action === "review" || companyDecision.official_decision === null;
  const latestDecision = companyDecision.history[0] ?? null;
  const viewedDecisionId = companyDecision.authority?.decision_id ?? decisionId;
  const isHistoricalDecision = decisionId !== null
    && latestDecision !== null
    && latestDecision.decision_id !== viewedDecisionId;
  const visibleBars = decisionId
    ? bars.filter((bar) => bar.session <= evidenceSession)
    : bars;

  return (
    <main className="page-shell stock-detail-page company-decision-page" id="main-content">
      <AppLink className="back-link" to={decisionId ? "/today" : "/screening"}>{decisionId ? "← 返回今日决策" : "← 返回筛选股票"}</AppLink>
      {isHistoricalDecision ? <aside className="company-history-notice" aria-label="历史决策提示">
        <div><strong>你正在查看历史决策</strong><p>页面只展示这条记录生成时已经保存的证据，不会用最新数据改写旧结论。</p></div>
        <AppLink to={`/stocks/${ticker}?decision=${latestDecision.decision_id}`}>查看 {latestDecision.session} 最新决策</AppLink>
      </aside> : null}
      <header className="stock-hero">
        <div><p className="eyebrow">{companySector} · UNIFIED DECISION</p><h1>{companyName}<span>{companyDecision.company.ticker}</span></h1><p className="stock-meta">证据截至 {evidenceSession} 收盘 · 数据覆盖 {factorCoverage === null ? "待确认" : `${Math.round(factorCoverage * 100)}%`}</p></div>
        <div className="stock-quote-stack"><div className="stock-quote"><strong>{evidencePrice === null ? "待确认" : `$${evidencePrice.toFixed(2)}`}</strong>{detail ? <span className={detail.change >= 0 ? "positive" : "negative"}>{detail.change >= 0 ? "+" : ""}{(detail.change * 100).toFixed(2)}%</span> : null}<small>日线调整后收盘价</small></div>{evidencePrice === null || isHistoricalDecision ? null : <LiveQuote quote={realtime.quotes[ticker] ?? null} referencePrice={evidencePrice} referenceSession={evidenceSession} />}</div>
      </header>

      <OfficialDecision decision={companyDecision} />

      {visibleBars.length ? <section className="chart-panel" aria-labelledby="chart-heading">
        <div className="section-heading"><div><p className="section-kicker">PRICE ACTION</p><h2 id="chart-heading">K 线与成交量</h2></div><div className="segmented-control range-control" aria-label="图表范围">{["6m", "1y", "5y"].map((value) => <button type="button" key={value} aria-pressed={range === value} onClick={() => setRange(value)}>{value.toUpperCase()}</button>)}</div></div>
        <CandlestickChart bars={visibleBars} ticker={ticker} />
      </section> : <section className="chart-panel company-supporting-unavailable" aria-labelledby="chart-heading"><p className="section-kicker">PRICE ACTION</p><h2 id="chart-heading">价格历史暂不可用</h2><p>当前没有与该页面匹配的可验证行情历史；这里保留正式个人决策，但不会补造 K 线。</p></section>}

      <div className="stock-analysis-grid">
        {factorDetails ? <section className="factor-panel"><div className="section-heading"><div><p className="section-kicker">FACTOR PROFILE</p><h2>{companyDecision.official_decision?.overlay_state === "holding_overlay" ? "持仓扩展因子画像" : "决策因子画像"}</h2></div><div className="hero-score"><strong>{companyDecision.price_and_factors.score === null ? "—" : Math.round(companyDecision.price_and_factors.score)}</strong><span>{rankLabel} {companyDecision.price_and_factors.rank === null ? "—" : `#${companyDecision.price_and_factors.rank}`}</span></div></div><div className="factor-bars"><ScoreBar label="动量" value={factorDetails.group_scores.momentum} weight={factorRole(formalFactorGroups, "momentum", referenceStrategy)} /><ScoreBar label="质量" value={factorDetails.group_scores.quality} weight={factorRole(formalFactorGroups, "quality", referenceStrategy)} /><ScoreBar label="估值" value={factorDetails.group_scores.value} weight={factorRole(formalFactorGroups, "value", referenceStrategy)} /><ScoreBar label="风险" value={factorDetails.group_scores.risk} weight={factorRole(formalFactorGroups, "risk", referenceStrategy)} /></div>{factorReasons.length ? <p className="factor-evidence-reasons">{factorReasons.join(" · ")}</p> : null}</section> : factors && !decisionId ? <section className="factor-panel"><div className="section-heading"><div><p className="section-kicker">FACTOR PROFILE</p><h2>因子画像</h2></div><div className="hero-score"><strong>{Math.round(factors.total_score)}</strong><span>综合排名 #{factors.rank}</span></div></div><div className="factor-bars"><ScoreBar label="动量" value={factors.momentum_score} weight="35%" /><ScoreBar label="质量" value={factors.quality_score} weight="25%" /><ScoreBar label="估值" value={factors.value_score} weight="15%" /><ScoreBar label="风险" value={factors.risk_score} weight="25%" /></div></section> : <section className="factor-panel company-supporting-unavailable"><p className="section-kicker">FACTOR PROFILE</p><h2>{decisionId ? "该历史决策未保存因子分项" : "因子明细暂不可用"}</h2><p>{decisionId ? "该记录生成时未保存因子分项；下一次实时数据快照会生成含完整证据的新决策，这里不会用新数据回填旧记录。" : "当前没有可验证的因子分项，因此这里不会补造解释。"}</p></section>}
        <section className="driver-panel"><p className="section-kicker">WHY IT RANKS</p><h2>排名解释</h2><div className="driver-list">{positiveDrivers.map((driver) => <div key={driver}><span className="driver-plus">+</span><p><strong>{driver}</strong><small>对当前横截面排名形成正贡献</small></p></div>)}{riskDriver ? <div><span className="driver-minus">!</span><p><strong>{riskDriver}</strong><small>当前最需要继续观察的维度</small></p></div> : <div><span className="driver-minus">!</span><p><strong>暂无单项风险驱动</strong><small>{needsDecisionReview ? "保持专项复核，不补写风险结论。" : "当前无额外风险项，不改变上方正式动作。"}</small></p></div>}</div></section>
      </div>

      <section className="quality-panel"><div><p className="section-kicker">DATA INTEGRITY</p><h2>数据质量</h2></div><div className="quality-items"><div><span>资格状态</span><strong>{factors ? (factors.eligible ? "通过" : "已排除") : needsDecisionReview ? "持仓专项复核" : "持仓扩展通过"}</strong></div><div><span>{decisionId ? "所需因子覆盖" : "因子覆盖"}</span><strong>{factorCoverage === null ? "待确认" : `${Math.round(factorCoverage * 100)}%`}</strong></div><div><span>筛选状态</span><strong>{factors ? (factors.status === "candidate" ? "候选" : factors.status === "watch" ? "观察" : "名单外") : "前 60 外"}</strong></div><div><span>基本面边界</span><strong>仅当前筛选</strong></div></div><p>当前基本面不会被回填进历史回测；价格基线回测只使用当时可见的历史价格和成分股信息。</p></section>

      <section className="company-decision-history" aria-labelledby="decision-history-heading">
        <div className="section-heading"><div><p className="section-kicker">DECISION HISTORY</p><h2 id="decision-history-heading">决策历史</h2></div><p>结论变化绑定快照、{referenceStrategy ? "参考基线" : "正式策略"}与组合身份，旧记录不会被覆盖。</p></div>
        {companyDecision.history.length ? <div className="company-history-list">{companyDecision.history.map((item, index) => {
          const isCurrent = item.decision_id === viewedDecisionId;
          const label = isCurrent ? "本次" : index === 0 ? "最新" : "历史";
          const contents = <><span>{label}</span><strong>{actionLabels[item.action]}</strong><p>目标权重 {percent(item.target_weight)}{item.target_shares === null ? "" : ` · ${shares.format(item.target_shares)} 股`}</p><time dateTime={item.generated_at}>{item.session}</time></>;
          return isCurrent
            ? <article key={item.decision_id}>{contents}</article>
            : <AppLink key={item.decision_id} className="company-history-link" to={`/stocks/${ticker}?decision=${item.decision_id}`} aria-label={`查看 ${item.session} ${label}决策`}>{contents}</AppLink>;
        })}</div> : <p className="company-history-empty">暂无可追溯的个人决策历史。</p>}
      </section>
    </main>
  );
}
