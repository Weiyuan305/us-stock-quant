import { Fragment, useEffect, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import type {
  FactorEvidence,
  FactorGateCode,
  FactorMetrics,
  FactorVersionDetail,
  FactorVersionSummary,
} from "../../api/contracts";
import { FactorEvidenceChart } from "./FactorEvidenceChart";

type FactorFilter = "all" | "reference" | "active" | "qualified_not_active" | "validating" | "inconclusive" | "rejected" | "blocked" | "failed";
type FactorDisplayState = FactorFilter | "loading" | "evidence_error";

const FILTERS: ReadonlyArray<[FactorFilter, string]> = [
  ["all", "全部"], ["reference", "参考基线"], ["active", "正式生效"], ["qualified_not_active", "通过未激活"],
  ["validating", "验证中"], ["inconclusive", "证据不足"], ["rejected", "已拒绝"],
  ["blocked", "数据阻断"], ["failed", "执行失败"],
];

const FAILURE_LABELS: Record<string, string> = {
  cost_rejected: "成本后失效",
  overfit_rejected: "过拟合拒绝",
  statistically_rejected: "统计显著性不足",
  redundant_rejected: "与既有因子冗余",
  coverage_insufficient: "点时覆盖不足",
  provider_rate_limited: "数据源限流，等待重试",
  provider_unavailable: "数据源不可用",
  data_stale: "数据过期",
  execution_failed: "自动验证执行失败",
};

function filterState(evidence: FactorEvidence | undefined): FactorFilter {
  if (!evidence) return "inconclusive";
  if (evidence.lifecycle_state === "active") return "active";
  if (["qualified_not_active", "strategy_candidate", "shadow"].includes(evidence.lifecycle_state)) return "qualified_not_active";
  if (["pending_backtest", "backtest_running"].includes(evidence.lifecycle_state)) return "validating";
  if (evidence.lifecycle_state === "blocked") return "blocked";
  if (evidence.lifecycle_state === "failed") return "failed";
  if (["rejected", "retired", "degraded", "suspended"].includes(evidence.lifecycle_state)) return "rejected";
  return "inconclusive";
}

function factorState(
  item: FactorVersionSummary,
  evidence: FactorEvidence | null | undefined,
): FactorDisplayState {
  if (item.created_by_run_id === null && item.latest_evaluation === null) return "reference";
  if (evidence === undefined) return "loading";
  if (evidence === null) return "evidence_error";
  return filterState(evidence);
}

function factorStateLabel(state: FactorDisplayState): string {
  if (state === "loading") return "读取生命周期";
  if (state === "evidence_error") return "证据读取失败";
  return state;
}

const METRIC_LABELS: ReadonlyArray<[keyof FactorMetrics, string]> = [
  ["minimum_price_market_sessions", "价格与市场交易日"],
  ["minimum_sec_quarters", "SEC 季度"],
  ["minimum_news_sessions", "新闻交易日"],
  ["minimum_news_clusters", "新闻事件簇"],
  ["minimum_median_coverage", "中位覆盖率"],
  ["minimum_fold_coverage", "分段最低覆盖率"],
  ["minimum_rank_ic_20d", "20 日 Rank IC"],
  ["minimum_icir", "ICIR"],
  ["minimum_direction_hit_rate", "方向命中率"],
  ["minimum_aligned_horizons", "同向周期数"],
  ["maximum_reverse_rank_ic", "反向 Rank IC"],
  ["minimum_quintile_fold_ratio", "五分位有效分段"],
  ["minimum_neutralized_rank_ic", "中性化 Rank IC"],
  ["maximum_rank_correlation", "既有因子最大相关"],
  ["minimum_ablation_sharpe_gain", "消融 Sharpe 增益"],
  ["minimum_deflated_sharpe_probability", "Deflated Sharpe 概率"],
  ["optional_source_coverage", "可选数据源覆盖"],
];

function metric(value: number | null): string {
  return value === null ? "—" : value.toFixed(3);
}

function verdictLabel(value?: string): string {
  return {
    qualified: "已通过 Judge",
    limited: "受限通过",
    blocked: "被阻断",
    failed: "统计检验未通过",
  }[value ?? ""] ?? "尚未评估";
}

function FactorDetailPanel({
  detail,
  evidence,
}: {
  detail: FactorVersionDetail;
  evidence: FactorEvidence | null | undefined;
}) {
  const evaluation = detail.evaluations.at(-1) ?? null;
  const reference = detail.version.created_by_run_id === null && evaluation === null;
  const reasonByCode = new Map<FactorGateCode, string>(
    evaluation?.gates.map((gate) => [gate.code, gate.reason]) ?? [],
  );
  return (
    <section
      className="factor-detail-panel"
      role="region"
      aria-label={`${detail.version.name}详情`}
    >
      <header>
        <div><span>FACTOR DETAIL</span><h3>因子详情</h3></div>
        <span className={`research-state verdict-${evaluation?.verdict ?? "pending"}`}>
          {reference ? "参考因子" : verdictLabel(evaluation?.verdict)}
        </span>
      </header>
      <dl className="factor-identity-grid">
        <div><dt>版本</dt><dd>{detail.version.id}</dd></div>
        <div><dt>家族</dt><dd>{detail.version.family}</dd></div>
        <div><dt>主周期</dt><dd>{detail.version.primary_horizon} 日</dd></div>
        <div><dt>方向</dt><dd>{detail.version.expected_direction === 1 ? "正向" : "反向"}</dd></div>
        <div><dt>可用时点</dt><dd>收盘后滞后 1 交易日</dd></div>
        <div><dt>缺失规则</dt><dd>保持 null，不填补</dd></div>
      </dl>
      <div className="factor-expression">
        <span>固定表达式</span>
        <code>{JSON.stringify(detail.expression)}</code>
      </div>
      {reference ? <p className="research-empty-copy">预置参考因子尚未通过独立固定 Judge，只能用于研究比较。</p> : null}
      {evidence ? <>
        <div className="factor-lifecycle-summary">
          <div><span>生命周期</span><strong>{reference ? "reference" : filterState(evidence)}</strong></div>
          <div><span>同家族累计试验</span><strong>{evidence.semantic_trial_count}</strong></div>
          <div><span>首个硬失败</span><strong>{evidence.first_hard_failure === null ? "无" : FAILURE_LABELS[evidence.first_hard_failure] ?? evidence.first_hard_failure}</strong></div>
          <div><span>不可变回测</span><strong>{evidence.backtest_id ?? "尚未生成"}</strong></div>
        </div>
        <FactorEvidenceChart evidence={evidence} />
        {evidence.partitions.length ? <div className="factor-partition-grid" aria-label="开发、滚动与留出分段">
          {evidence.partitions.map((partition) => <article key={partition.partition}><strong>{partition.partition}</strong><span>{partition.start_session} → {partition.end_session}</span><small>{partition.checksum.slice(0, 12)}</small></article>)}
        </div> : <p className="research-empty-copy">尚无可核验的开发、滚动和最终留出分段。</p>}
      </> : reference ? null : evidence === undefined
        ? <p className="research-empty-copy">正在读取生命周期证据。</p>
        : <p className="research-inline-error" role="alert">证据读取失败，请重试；本次接口错误不作为 Judge 结论。</p>}
      {evaluation ? (
        <div className="factor-gate-table" role="table" aria-label="因子 Judge 指标">
          <div role="row" className="factor-gate-head">
            <span role="columnheader">指标</span><span role="columnheader">实值</span>
            <span role="columnheader">结论与原因</span>
          </div>
          {METRIC_LABELS.map(([key, label]) => {
            const gate = evaluation.gates.find((item) => item.code === key);
            return (
              <div role="row" key={key}>
                <strong role="cell">{label}</strong>
                <span role="cell">{metric(evaluation.metrics[key])}</span>
                <p role="cell">
                  <b className={`gate-${gate?.state ?? "not_applicable"}`}>
                    {gate?.state ?? "not_applicable"}
                  </b>
                  {reasonByCode.get(key) ?? "该指标没有可用证据。"}
                </p>
              </div>
            );
          })}
        </div>
      ) : <p className="research-empty-copy">{reference ? "参考因子尚无固定 Judge 评估。" : "该版本尚无固定 Judge 评估。"}</p>}
    </section>
  );
}

export function FactorLibrary() {
  const api = useApi();
  const [items, setItems] = useState<FactorVersionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<FactorVersionDetail | null>(null);
  const [evidenceById, setEvidenceById] = useState<Record<string, FactorEvidence | null>>({});
  const [filter, setFilter] = useState<FactorFilter>("all");
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    void api.factorVersions(50, undefined, controller.signal).then(async (page) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      const requestedId = new URLSearchParams(window.location.search).get("factor");
      const requested = page.items.find((item) => item.id === requestedId)?.id ?? null;
      setSelectedId((current) => current ?? requested ?? page.items[0]?.id ?? null);
      const resolved = await Promise.all(page.items.map(async (item) => {
        try {
          return [item.id, await api.factorEvidence(item.id, controller.signal)] as const;
        } catch {
          return [item.id, null] as const;
        }
      }));
      if (!controller.signal.aborted) setEvidenceById(Object.fromEntries(resolved));
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return undefined;
    }
    const controller = new AbortController();
    setDetailLoading(true);
    void api.factorVersion(selectedId, controller.signal).then((value) => {
      if (!controller.signal.aborted) setDetail(value);
    }).catch(() => {
      if (!controller.signal.aborted) setDetail(null);
    }).finally(() => {
      if (!controller.signal.aborted) setDetailLoading(false);
    });
    return () => controller.abort();
  }, [api, selectedId]);

  const visibleItems = items.filter((item) => (
    filter === "all" || factorState(item, evidenceById[item.id]) === filter
  ));

  return (
    <section className="research-domain" aria-labelledby="factor-library-title">
      <header className="research-domain-heading">
        <div><span>02 · REGISTRY</span><h2 id="factor-library-title">因子库</h2></div>
        <p>只展示持久化版本、固定表达式和独立 Judge 证据。</p>
      </header>
      {loading ? <p className="research-loading">正在读取因子版本</p> : null}
      {error ? <p className="research-inline-error" role="alert">因子库暂时不可用。既有正式策略不受影响。</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="research-empty-state"><h3>还没有因子版本</h3><p>Agent 形成版本并完成 Judge 后会出现在这里。</p></div>
      ) : null}
      {items.length ? <div className="factor-filter-bar" role="group" aria-label="因子生命周期筛选">
        {FILTERS.map(([value, label]) => <button type="button" key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}
      </div> : null}
      {items.length ? (
        <div className="factor-library-layout" aria-label="因子版本注册表">
          {visibleItems.map((item) => {
            const selected = selectedId === item.id;
            const displayState = factorState(item, evidenceById[item.id]);
            return (
              <Fragment key={item.id}>
                <button
                  type="button"
                  className={`factor-registry-row${selected ? " selected" : ""}`}
                  aria-current={selected ? "true" : undefined}
                  onClick={() => setSelectedId(item.id)}
                >
                  <span><strong>{item.name}</strong><small>{item.id}</small></span>
                  <span>{item.family}</span>
                  <span>{item.primary_horizon} 日</span>
                  <b>{factorStateLabel(displayState)}</b>
                </button>
                {selected ? (
                  detailLoading || detail?.version.id !== item.id
                    ? <p className="factor-detail-loading">正在读取因子详情</p>
                    : <FactorDetailPanel detail={detail} evidence={evidenceById[item.id]} />
                ) : null}
              </Fragment>
            );
          })}
          {!visibleItems.length ? <p className="research-empty-copy">当前筛选下没有因子。</p> : null}
        </div>
      ) : null}
    </section>
  );
}
