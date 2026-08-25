import { useEffect, useState } from "react";
import type { ApiClient } from "../../api/client";
import type { OperationsStatus } from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";

function evidenceLabel(name: string, state: string): string {
  if (name === "SIP" && state === "unavailable") return "正式 VWAP 尚不可用";
  if (name === "SIP" && state === "stale") return "正式 VWAP 覆盖待更新";
  if (name === "公司行动" && state === "healthy") return "公司行动 双源健康";
  if (name === "SEC" && state === "healthy") return "SEC 点时因子健康";
  const label = state === "healthy" ? "健康" : state === "partial" ? "部分可用" : state === "stale" ? "已过期" : "不可用";
  return `${name} ${label}`;
}

export function OperationsStatusPanel({ client }: { client?: ApiClient }) {
  const contextClient = useApi();
  const api = client ?? contextClient;
  const [status, setStatus] = useState<OperationsStatus | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    api.operationsStatus(controller.signal).then(
      (value) => { setStatus(value); setFailed(false); },
      () => { if (!controller.signal.aborted) setFailed(true); },
    );
    return () => controller.abort();
  }, [api]);

  return (
    <section className="operations-status-panel" aria-labelledby="operations-status-title">
      <div className="section-heading">
        <div><p className="eyebrow">LOCAL OPERATIONS</p><h2 id="operations-status-title">本机研究运行</h2></div>
      </div>
      {failed ? <p className="operations-safe-error" role="status">运行状态暂时不可读取</p> : status === null ? <p role="status">正在读取真实运行状态…</p> : (
        <div className="operations-status-grid">
          <article><span>调度</span><strong>{status.runner === "idle" ? "等待下一次" : "正在运行"}</strong><small>{status.last_completed_session === null ? "尚无成功运行" : `最近运行 ${status.last_completed_session}`}</small></article>
          <article><span>正式证据</span><strong>{evidenceLabel("SIP", status.evidence.sip)}</strong><small><span>{evidenceLabel("公司行动", status.evidence.corporate_actions)}</span> · <span>{evidenceLabel("SEC", status.evidence.sec)}</span></small></article>
          <article><span>备份</span><strong>{status.backup.state === "healthy" ? "校验通过" : "尚无可恢复备份"}</strong><small>{status.backup.last_verified_at === null ? "等待首次运行" : `校验于 ${new Date(status.backup.last_verified_at).toLocaleString()}`}</small></article>
          <article><span>自然积累</span><strong>月末观察 {status.maturity.monthly_observations} / {status.maturity.monthly_required}</strong><small>影子交易日 {status.maturity.shadow_sessions} / {status.maturity.shadow_required}</small></article>
        </div>
      )}
    </section>
  );
}
