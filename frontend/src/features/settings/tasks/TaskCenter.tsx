import { useEffect, useState } from "react";
import type { DesktopTaskSummary } from "../../../api/contracts";
import { ApiClient, ApiError } from "../../../api/client";
import { useApi } from "../../../app/ApiProvider";

export function TaskCenter({ api: suppliedApi }: { api?: ApiClient } = {}) {
  const contextApi = useApi();
  const api = suppliedApi ?? contextApi;
  const [summary, setSummary] = useState<DesktopTaskSummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api.desktopTasks(controller.signal).then(setSummary, (reason) => {
      if (!controller.signal.aborted) setError(reason instanceof ApiError ? reason.message : "无法读取任务状态。");
    });
    return () => controller.abort();
  }, [api]);

  const update = async (action: () => Promise<DesktopTaskSummary>) => {
    setBusy(true); setError(null);
    try { setSummary(await action()); }
    catch (reason) { setError(reason instanceof ApiError ? reason.message : "任务操作未完成。"); }
    finally { setBusy(false); }
  };

  return <section className="task-center" aria-labelledby="task-center-title">
    <header className="settings-section-heading"><div><p className="eyebrow">BACKGROUND</p><h2 id="task-center-title">任务中心</h2></div><p>只展示服务端持久化的数量与重试时间。AI 与 Agent 不会在后台自动运行。</p></header>
    {error && <p role="alert" className="settings-error">{error}</p>}
    {!summary ? <p role="status">正在读取本机任务…</p> : <div className="task-summary-card">
      <div><strong>{summary.completed} / {summary.total}</strong><span>历史数据已完成</span></div>
      <dl>
        <div><dt>失败</dt><dd>{summary.failed}</dd></div>
        <div><dt>限流等待</dt><dd>{summary.rate_limited}</dd></div>
        <div><dt>当前代码</dt><dd>{summary.current_symbol ?? "—"}</dd></div>
        <div><dt>下次重试</dt><dd>{summary.next_retry_at ? new Date(summary.next_retry_at).toLocaleString("zh-CN") : "无需等待"}</dd></div>
      </dl>
      <div className="provider-actions">
        <button type="button" disabled={busy || summary.paused} onClick={() => void update(() => api.refreshDesktopTasks())}>立即刷新</button>
        <button type="button" disabled={busy} onClick={() => void update(() => api.pauseDesktopTasks(!summary.paused))}>{summary.paused ? "继续后台任务" : "暂停后台任务"}</button>
      </div>
      {summary.blockers.map((blocker, index) => <p key={`${blocker.code}-${index}`} className="task-blocker">{blocker.code === "rate_limited" ? "数据源额度已用完，系统会在明确时间后继续。" : blocker.code === "critical_task_failed" ? "存在需要处理的失败，请查看数据源测试。" : "真实历史数据仍在初始化。"}</p>)}
    </div>}
  </section>;
}
