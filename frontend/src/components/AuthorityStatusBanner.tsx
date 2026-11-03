import type { DataAuthorityStatus, DataAuthorityStatusState } from "../api/contracts";

const stateCopy: Record<DataAuthorityStatusState, { title: string; detail: string }> = {
  ready: {
    title: "正式数据已就绪",
    detail: "当前决策读取已通过授权、点时和双源证据校验的正式快照。",
  },
  partial: {
    title: "正式数据部分就绪",
    detail: "合格股票继续研究，证据不足的股票已单独隔离并保留原因。",
  },
  using_last_qualified: {
    title: "正在使用最近合格快照",
    detail: "新候选快照仍在补齐或复核；系统没有覆盖上一版已验证结果。",
  },
  license_missing: {
    title: "需要确认数据使用条款",
    detail: "正式抓取尚未启动。请在更多页面逐项查看并明确确认来源条款。",
  },
  reauthorization_required: {
    title: "数据授权需要重新确认",
    detail: "条款内容或授权期限已变化；重新确认前不会发布新的正式快照。",
  },
  rate_limited: {
    title: "数据源限流，已安排继续同步",
    detail: "已保存当前进度，到达下一可用窗口后会自动继续，不会用缺失数据补位。",
  },
  bootstrap_in_progress: {
    title: "正在构建正式历史数据",
    detail: "历史数据按配额分批落盘和校验，完成前不会冒充正式回测样本。",
  },
  provider_unavailable: {
    title: "数据源暂时无法连接",
    detail: "请求失败已分类记录；最近合格快照如存在仍会保留。",
  },
  schema_changed: {
    title: "数据格式已变化，需要重新校验",
    detail: "解析器已停止接纳未知结构，避免把错列或缺列写入正式证据。",
  },
  evidence_mismatch: {
    title: "双源证据不一致，当前候选未发布",
    detail: "主证据与独立核验存在差异；相关范围会先复核，不会静默选择其中一个。",
  },
  point_in_time_incomplete: {
    title: "点时证据不完整，相关股票已隔离",
    detail: "历史成分、公司行动或当时可得基本面不足，相关样本不会进入正式结论。",
  },
};

export function AuthorityStatusBanner({ status }: { status: DataAuthorityStatus }) {
  const copy = stateCopy[status.state];
  const retry = status.progress.next_retry_at
    ? new Date(status.progress.next_retry_at).toLocaleString("zh-CN")
    : null;
  return (
    <aside className={`data-status authority-status status-${status.state}`} aria-label="正式数据权威状态">
      <span className="status-glyph" aria-hidden="true">
        {status.state === "ready" ? "✓" : status.state === "using_last_qualified" ? "↺" : "•"}
      </span>
      <div>
        <div className="status-heading">
          <strong>{copy.title}</strong>
          <span>{status.progress.total > 0 ? `${status.progress.total} 源正式证据` : "正式证据"}</span>
        </div>
        <p>{copy.detail}{status.latest_session ? ` · 最近交易日 ${status.latest_session}` : ""}</p>
        {status.progress.total > 0 ? (
          <p className="status-detail">
            <strong>{status.progress.completed} / {status.progress.total}</strong>
            {retry ? ` · 预计 ${retry} 自动继续` : " · 正在按队列处理"}
          </p>
        ) : null}
      </div>
    </aside>
  );
}
