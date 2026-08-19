import { Fragment, useEffect, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import type {
  FactorGateCode,
  FactorMetrics,
  FactorVersionDetail,
  FactorVersionSummary,
} from "../../api/contracts";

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
    failed: "评估失败",
  }[value ?? ""] ?? "尚未评估";
}

function FactorDetailPanel({ detail }: { detail: FactorVersionDetail }) {
  const evaluation = detail.evaluations.at(-1) ?? null;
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
          {verdictLabel(evaluation?.verdict)}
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
      ) : <p className="research-empty-copy">该版本尚无固定 Judge 评估。</p>}
    </section>
  );
}

export function FactorLibrary() {
  const api = useApi();
  const [items, setItems] = useState<FactorVersionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<FactorVersionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    void api.factorVersions(50, undefined, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      setSelectedId((current) => current ?? page.items[0]?.id ?? null);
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

  return (
    <section className="research-domain" aria-labelledby="factor-library-title">
      <header className="research-domain-heading">
        <div><span>02 · REGISTRY</span><h2 id="factor-library-title">因子库</h2></div>
        <p>只展示持久化版本、固定表达式和独立 Judge 证据。</p>
      </header>
      {loading ? <p className="research-loading">正在读取正式因子版本</p> : null}
      {error ? <p className="research-inline-error" role="alert">因子库暂时不可用。既有正式策略不受影响。</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="research-empty-state"><h3>还没有正式因子版本</h3><p>Agent 形成版本并完成 Judge 后会出现在这里。</p></div>
      ) : null}
      {items.length ? (
        <div className="factor-library-layout" aria-label="因子版本注册表">
          {items.map((item) => {
            const selected = selectedId === item.id;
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
                  <b>{verdictLabel(item.latest_evaluation?.verdict)}</b>
                </button>
                {selected ? (
                  detailLoading || detail?.version.id !== item.id
                    ? <p className="factor-detail-loading">正在读取因子详情</p>
                    : <FactorDetailPanel detail={detail} />
                ) : null}
              </Fragment>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}
