import type { DataStatus } from "../api/contracts";

const stateCopy = {
  fresh: { title: "数据已就绪", action: "可以生成今日筛选与模拟信号" },
  stale: { title: "仅查看缓存", action: "数据落后 1–3 个交易日，刷新前不会生成新信号" },
  blocked: { title: "需要刷新数据", action: "数据已超过安全时限，研究运行已阻止" },
  partial: { title: "主体数据可用", action: "异常股票已单独隔离，其余股票可以正常研究" },
} as const;

export function DataStatusBanner({ status }: { status: DataStatus }) {
  const copy = stateCopy[status.state];
  return (
    <aside className={`data-status status-${status.state}`} aria-label="数据状态">
      <span className="status-glyph" aria-hidden="true">{status.state === "fresh" ? "✓" : status.state === "blocked" ? "!" : "•"}</span>
      <div>
        <div className="status-heading">
          <strong>{copy.title}</strong>
          <span>{status.mode === "demo" ? "演示数据" : "免费多源数据"}</span>
        </div>
        <p>{copy.action} · 最近交易日 {status.latest_session}</p>
        {status.partial_count > 0 && <p className="status-detail">{status.partial_count} 只股票已单独排除，并保留原因。</p>}
      </div>
    </aside>
  );
}
