import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError } from "../../api/client";
import type { FactorDiscoveryBatch, FactorDiscoveryCandidateState } from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";

const TEMPLATE_ID = "northstar-public-evidence-ten-v1" as const;
const STATE_LABELS: Record<FactorDiscoveryCandidateState, string> = {
  registered: "已登记",
  development_running: "开发回测中",
  development_completed: "开发回测完成",
  judge_locked: "固定 Judge 运行中",
  qualified: "通过 Judge",
  rejected: "统计拒绝",
  blocked: "数据阻断",
  failed: "执行失败",
};

function requestKey(): string {
  const suffix = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `factor-discovery-${suffix}`;
}

function needsPolling(batch: FactorDiscoveryBatch): boolean {
  if (["registered", "running"].includes(batch.state)) return true;
  if (batch.state !== "completed") return false;
  if (batch.blend === null) return true;
  if (batch.blend.state !== "created") return false;
  return batch.challenger_strategy_version_id === null || batch.strategy_lifecycle_state === null;
}

export function FactorDiscoveryBatches() {
  const api = useApi();
  const [items, setItems] = useState<FactorDiscoveryBatch[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selected = useMemo(
    () => items.find((item) => item.id === selectedId) ?? items[0] ?? null,
    [items, selectedId],
  );

  const replace = useCallback((batch: FactorDiscoveryBatch) => {
    setItems((current) => [batch, ...current.filter((item) => item.id !== batch.id)]);
    setSelectedId(batch.id);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    void api.factorDiscoveryBatches(20, undefined, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      setSelectedId((current) => current ?? page.items[0]?.id ?? null);
    }).catch(() => {
      if (!controller.signal.aborted) setError("因子发现历史暂时无法读取。不会把未知结果显示为通过。");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api]);

  useEffect(() => {
    if (!selected || !needsPolling(selected)) return undefined;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      void api.factorDiscoveryBatch(selected.id, controller.signal).then((batch) => {
        if (!controller.signal.aborted) replace(batch);
      }).catch(() => {
        if (!controller.signal.aborted) setError("批次进度暂时无法刷新，已保存证据不会丢失。");
      });
    }, 2000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [api, replace, selected]);

  const create = async () => {
    setSubmitting(true);
    setError(null);
    try {
      replace(await api.createFactorDiscoveryBatch(TEMPLATE_ID, requestKey()));
    } catch (reason) {
      setError(
        reason instanceof ApiError && reason.code === "factor_discovery_data_not_ready"
          ? "真实点时历史尚未完整，固定 Judge 不会使用缺失数据或演示数据代替。请先完成真实数据初始化。"
          : "固定十因子批次未能创建。请检查真实数据初始化和研究服务状态。",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const resume = async () => {
    if (!selected || selected.counts.failed === 0 || needsPolling(selected)) return;
    setSubmitting(true);
    setError(null);
    try {
      replace(await api.resumeFactorDiscoveryBatch(selected.id));
    } catch {
      setError("执行失败项未能恢复；已拒绝和数据阻断项不会被重复试验。");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="research-domain discovery-batches" aria-labelledby="discovery-batches-title">
      <header className="research-domain-heading">
        <div><span>01 · PREREGISTERED</span><h2 id="discovery-batches-title">因子发现批次</h2></div>
        <p>十个公开研究假设分别通过点时数据、固定 Judge 和留出验证；批次完成不代表全部有效。</p>
      </header>
      <div className="discovery-toolbar">
        <button type="button" className="primary-button" disabled={submitting} onClick={() => void create()}>
          {submitting ? "正在提交" : "运行固定十因子批次"}
        </button>
        <span>真实 LIVE 数据 · 不自动激活策略 · 不执行交易</span>
      </div>
      {loading ? <p className="research-loading">正在读取不可变批次</p> : null}
      {error ? <p className="research-inline-error" role="alert">{error}</p> : null}
      {!loading && !selected ? <div className="research-empty-state"><h3>还没有发现批次</h3><p>运行后会预登记十次试验，并逐项保存真实结果。</p></div> : null}
      {selected ? <>
        <div className="discovery-batch-head">
          <div><span>批次状态</span><strong>{needsPolling(selected) ? "运行中" : selected.state === "completed" ? "已完成" : selected.state === "partial" ? "部分完成" : "运行中"}</strong></div>
          <div><span>通过</span><strong className="qualified">通过 {selected.counts.qualified}</strong></div>
          <div><span>拒绝</span><strong className="rejected">拒绝 {selected.counts.rejected}</strong></div>
          <div><span>阻断</span><strong className="blocked">阻断 {selected.counts.blocked}</strong></div>
          <div><span>系统故障</span><strong className="failed">执行失败 {selected.counts.failed}</strong></div>
        </div>
        <div className="discovery-batch-meta">
          <code>{selected.id}</code><span>上下文 {selected.context_snapshot_id}</span>
          <time dateTime={selected.created_at}>{new Date(selected.created_at).toLocaleString()}</time>
          {selected.counts.failed > 0 ? <button type="button" disabled={submitting || needsPolling(selected)} onClick={() => void resume()}>重试执行失败项</button> : null}
        </div>
        <ol className="discovery-candidates">
          {selected.candidates.map((candidate) => <li key={candidate.id} data-testid="discovery-candidate">
            <span>{String(candidate.sequence).padStart(2, "0")}</span>
            <div><strong>{candidate.name}</strong><small>{candidate.family} · {candidate.factor_version_id}</small></div>
            <b className={`candidate-${candidate.state}`}>{STATE_LABELS[candidate.state]}</b>
            <a href={`/research?view=factors&factor=${encodeURIComponent(candidate.factor_version_id)}`}>查看因子证据</a>
          </li>)}
        </ol>
        {selected.blend ? <section className="discovery-blend" aria-label="多因子机械组合">
          <div><span>组合状态</span><strong>{selected.blend.state === "created" ? "已按家族等权生成" : "未生成挑战者"}</strong></div>
          <div><span>入选因子</span><strong>{selected.blend.included_factor_ids.length}</strong></div>
          <div><span>策略版本</span><code>{selected.challenger_strategy_version_id ?? "尚未生成"}</code></div>
          <p>{selected.blend.state === "created" ? "权重只按家族等权和组内等权计算，不使用留出收益优化。" : "至少三个不同家族通过且开发期证据完整后才会生成挑战者。"}</p>
        </section> : null}
        <p className="discovery-boundary-note">
          只有“通过 Judge”的因子能进入机械组合；统计拒绝和数据阻断不可普通重试，执行失败才可沿用原试验身份恢复。
        </p>
      </> : null}
    </section>
  );
}
