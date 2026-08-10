import type { Run } from "../api/contracts";

export function RunProgress({ run }: { run: Run }) {
  if (run.state === "failed") {
    return <div className="run-progress run-failed" role="alert">{run.error?.message ?? "研究运行失败"}</div>;
  }
  if (run.kind === "ai_single_stock" && (run.state === "queued" || run.state === "running")) {
    return (
      <div className="run-progress" role="status" aria-live="polite">
        <div className="run-progress-copy">
          <span>多智能体分析进行中</span>
          <strong>预计 10–30 分钟</strong>
        </div>
      </div>
    );
  }
  const percentage = Math.round(run.progress * 100);
  return (
    <div className="run-progress" role="status" aria-live="polite">
      <div className="run-progress-copy">
        <span>{run.state === "succeeded" ? "运行完成" : "正在运行"}</span>
        <strong>{percentage}%</strong>
      </div>
      <div className="progress-track" aria-hidden="true"><span style={{ width: `${percentage}%` }} /></div>
    </div>
  );
}
