import type { EvidenceCheckState, EvidenceStatus, StrategyEvidence } from "../../api/contracts";

const statusCopy: Record<EvidenceStatus, string> = {
  blocked: "已阻断",
  unvalidated: "未验证",
  research_only: "仅研究",
  paper_ready: "可模拟验证",
};

const checkCopy: Record<EvidenceCheckState, string> = {
  passed: "通过",
  failed: "未通过",
  limited: "受限",
};

const strategyCopy: Record<StrategyEvidence["strategy"], string> = {
  "price-baseline-v2": "价格策略 V2",
  "current-multifactor-v2": "当前四因子 V2",
};

function createdAtCopy(value: string | null) {
  if (value === null) return "尚无验证时间";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function StrategyEvidencePanel({ evidence }: { evidence: StrategyEvidence }) {
  return (
    <section
      className={`strategy-evidence strategy-evidence-${evidence.status}`}
      role="status"
      aria-label="策略可信度"
    >
      <div className="evidence-summary">
        <p className="section-kicker">VALIDATION EVIDENCE</p>
        <div className="evidence-title-row">
          <h2>策略可信度</h2>
          <strong>{statusCopy[evidence.status]}</strong>
        </div>
        <p>{strategyCopy[evidence.strategy]} · {evidence.mode === "live" ? "真实数据" : "演示数据"}</p>
        <dl>
          <div><dt>数据快照</dt><dd><code>{evidence.snapshot_id}</code></dd></div>
          <div><dt>回测记录</dt><dd>{evidence.backtest_id ?? "尚无匹配回测"}</dd></div>
          <div><dt>验证时间</dt><dd>{createdAtCopy(evidence.created_at)}</dd></div>
        </dl>
      </div>
      <div className="evidence-audit">
        <ul className="evidence-checks" aria-label="验证检查项">
          {evidence.checks.map((check) => (
            <li key={check.code}>
              <span className={`evidence-check-state evidence-check-${check.state}`}>
                {checkCopy[check.state]}
              </span>
              <p>{check.message}</p>
            </li>
          ))}
        </ul>
        {evidence.limitations.length > 0 ? (
          <div className="evidence-limitations">
            <strong>当前限制</strong>
            <ul>{evidence.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
        ) : null}
        <p className="evidence-disclaimer">证据状态不代表未来收益，也不是实盘资格。</p>
      </div>
    </section>
  );
}
