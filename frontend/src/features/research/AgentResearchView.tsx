import { EquityCurve } from "../../components/EquityCurve";
import type {
  QuantResearchRun,
  QuantResearchTimelineItem,
} from "../../api/contracts";
import type {
  AgentResearchModel,
  ObservatoryGate,
  ObservatoryMetricSet,
} from "./agentResearchModel";

interface AgentResearchViewProps {
  model: AgentResearchModel;
  question: string;
  maxRounds: number;
  includeTradingReports: boolean;
  working: string | null;
  error: string | null;
  activeRun: QuantResearchRun | null;
  timeline: QuantResearchTimelineItem[];
  history: QuantResearchRun[];
  nextCursor: string | null;
  onQuestionChange: (question: string) => void;
  onMaxRoundsChange: (rounds: number) => void;
  onIncludeTradingReportsChange: (included: boolean) => void;
  onStart: () => Promise<void> | void;
  onApprove: () => Promise<void> | void;
  onReject: () => Promise<void> | void;
  onResume: () => Promise<void> | void;
  onCancel: () => Promise<void> | void;
  onSelectRun: (runId: string) => Promise<void> | void;
  onLoadMore: () => Promise<void> | void;
}

const ROUND_OPTIONS = Array.from({ length: 18 }, (_, index) => index + 3);

const STATUS_LABELS = {
  blocked: "研究阻断",
  unvalidated: "尚未验证",
  research_only: "仅研究",
  paper_ready: "纸面研究就绪",
} as const;

const GATE_LABELS: Record<ObservatoryGate["state"], string> = {
  passed: "已通过",
  limited: "受限",
  failed: "失败",
  unavailable: "未提供",
};

const RUN_STATE_LABELS: Record<QuantResearchRun["state"], string> = {
  queued: "排队中",
  running: "运行中",
  awaiting_approval: "等待人工批准",
  paused: "已暂停",
  stopped_early: "达到停止条件",
  succeeded: "已完成",
  rejected: "已拒绝",
  cancelled: "已取消",
  failed: "运行失败",
};

const ACTIVE_RUN_STATES = new Set<QuantResearchRun["state"]>([
  "queued",
  "running",
  "awaiting_approval",
  "paused",
]);

function formatPercent(value: number | null, digits = 2): string {
  return value === null ? "—" : `${(value * 100).toFixed(digits)}%`;
}

function formatDrawdown(value: number | null): string {
  return value === null ? "—" : `-${Math.abs(value * 100).toFixed(2)}%`;
}

function formatNumber(value: number | null, digits = 2): string {
  return value === null ? "—" : value.toFixed(digits);
}

function formatCurrency(value: number | null): string {
  return value === null
    ? "—"
    : new Intl.NumberFormat("zh-CN", {
      style: "currency",
      currency: "USD",
      maximumFractionDigits: 0,
    }).format(value);
}

function formatDateTime(value: string | null): string {
  if (!value) return "尚未生成";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "时间不可用";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function MetricRow({ metrics }: { metrics: ObservatoryMetricSet }) {
  const values = [
    { label: "样本年化", value: formatPercent(metrics.cagr) },
    { label: "最大回撤", value: formatDrawdown(metrics.maximumDrawdown) },
    { label: "Sharpe", value: formatNumber(metrics.sharpe) },
    { label: "总换手", value: formatPercent(metrics.turnover, 1) },
    { label: "累计成本", value: formatCurrency(metrics.costs) },
  ];
  return (
    <dl className="agent-metric-row">
      {values.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function GateItem({ gate, index }: { gate: ObservatoryGate; index: number }) {
  return (
    <li className={`agent-gate agent-gate-${gate.state}`}>
      <span className="agent-gate-index" aria-hidden="true">{index + 1}</span>
      <div>
        <strong>{gate.label}</strong>
        <span className="agent-gate-state">{GATE_LABELS[gate.state]}</span>
        <p>{gate.detail}</p>
      </div>
    </li>
  );
}

export function AgentResearchView({
  model,
  question,
  maxRounds,
  includeTradingReports,
  working,
  error,
  activeRun,
  timeline,
  history,
  nextCursor,
  onQuestionChange,
  onMaxRoundsChange,
  onIncludeTradingReportsChange,
  onStart,
  onApprove,
  onReject,
  onResume,
  onCancel,
  onSelectRun,
  onLoadMore,
}: AgentResearchViewProps) {
  const evidenceAvailable = model.gates.filter((gate) => gate.state !== "unavailable").length;
  const evidencePassed = model.gates.filter((gate) => gate.state === "passed").length;
  const latestTimeline = timeline.at(-1) ?? null;
  const lifecycleState = [...timeline].reverse().map((entry) => entry.evidence.lifecycle_state).find((value) => typeof value === "string") as string | undefined;
  const heartbeatAge = activeRun ? Date.now() - new Date(activeRun.updated_at).valueOf() : 0;
  const stalled = Boolean(activeRun && ACTIVE_RUN_STATES.has(activeRun.state) && Number.isFinite(heartbeatAge) && heartbeatAge > 5 * 60 * 1000);

  return (
    <section className="agent-observatory" aria-labelledby="agent-research-title">
      <header className="agent-observatory-heading">
        <div className="agent-observatory-intro">
          <p className="eyebrow">AGENT RESEARCH · SHADOW VALIDATION</p>
          <h1 id="agent-research-title">先在影子里证明，再进入真实决策。</h1>
          <p className="lede">
            Agent 可以提出策略，但只有独立样本、风险约束与持仓影响全部通过，
            才能进入人工晋级评审。
          </p>
        </div>
        <div className="agent-observatory-controls">
          <div className="agent-evidence-progress">
            <div>
              <span>当前证据</span>
              <strong>{evidencePassed} 项通过 · {evidenceAvailable} / {model.gates.length} 项已有记录</strong>
            </div>
            <progress value={evidenceAvailable} max={model.gates.length} aria-label="当前研究证据完整度" />
          </div>
          <label className="agent-question-field">
            <span>本次研究目标</span>
            <textarea
              aria-label="本次研究目标"
              value={question}
              maxLength={2000}
              disabled={working !== null}
              onChange={(event) => onQuestionChange(event.target.value)}
            />
          </label>
          <div className="agent-control-row">
            <label>
              <span>最大研究轮数</span>
              <select
                aria-label="最大研究轮数"
                value={maxRounds}
                disabled={working !== null}
                onChange={(event) => onMaxRoundsChange(Number(event.target.value))}
              >
                {ROUND_OPTIONS.map((rounds) => (
                  <option key={rounds} value={rounds}>{rounds} 轮</option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="agent-preflight-button"
              disabled={working !== null || question.trim().length < 8 || Boolean(
                activeRun && ACTIVE_RUN_STATES.has(activeRun.state),
              )}
              onClick={() => void onStart()}
            >
              {working === "create" ? "正在冻结 LIVE 数据…" : "开始真实 Agent 研究"}
            </button>
          </div>
          <label className="agent-report-option">
            <input
              type="checkbox"
              checked={includeTradingReports}
              disabled={working !== null}
              onChange={(event) => onIncludeTradingReportsChange(event.target.checked)}
            />
            <span>把已保存的 TradingAgents 报告纳入只读研究上下文</span>
          </label>
          <p className="agent-control-note">创建后先冻结 LIVE 数据与正式策略版本；只有你批准后，才会调用模型并进入固定 Judge 的 AutoQuant 实验。</p>
          {error ? <p className="agent-preflight-error" role="alert">{error}</p> : null}
        </div>
      </header>

      <section className="agent-run-console" aria-labelledby="agent-run-console-title">
        <div className="agent-section-heading compact">
          <div><span>真实运行</span><h2 id="agent-run-console-title">当前 Agent Run</h2></div>
          <p>不显示推测百分比，只显示已持久化的节点、轮次和状态。</p>
        </div>
        {activeRun ? (
          <div className="agent-run-console-grid">
            <div className="agent-run-state">
              <span className={`agent-run-badge state-${activeRun.state}`}>{RUN_STATE_LABELS[activeRun.state]}</span>
              <strong>{activeRun.question}</strong>
              <p>节点 {activeRun.current_node} · 已完成 {activeRun.completed_rounds} / {activeRun.max_rounds} 轮</p>
              <dl>
                <div><dt>LIVE 快照</dt><dd>{activeRun.context?.snapshot_id ?? "正在冻结"}</dd></div>
                <div><dt>正式策略</dt><dd>{activeRun.context?.strategy_id ?? "正在绑定"}</dd></div>
                <div><dt>Campaign</dt><dd>{activeRun.campaign_id ?? "尚未创建"}</dd></div>
                <div><dt>生命周期阶段</dt><dd>{lifecycleState ?? activeRun.current_node}</dd></div>
                <div><dt>最近心跳</dt><dd>{formatDateTime(activeRun.updated_at)}{stalled ? " · 已停滞" : ""}</dd></div>
                <div><dt>模型调用 / 费用</dt><dd>未单独计量 · 以模型账单为准</dd></div>
                <div><dt>等待原因</dt><dd>{activeRun.stop_reason ?? (activeRun.state === "awaiting_approval" ? "人工审批门槛" : latestTimeline?.detail ?? "无")}</dd></div>
                <div><dt>可恢复性</dt><dd>{activeRun.error?.retryable ? "可重试" : stalled ? "可从持久化节点恢复" : "当前无需恢复"}</dd></div>
              </dl>
              {activeRun.stop_reason ? <p className="agent-run-reason">{activeRun.stop_reason}</p> : null}
              {activeRun.error ? <p className="agent-preflight-error" role="alert">{activeRun.error.message}</p> : null}
              <div className="agent-run-actions">
                {activeRun.state === "awaiting_approval" ? (
                  <>
                    <button type="button" disabled={working !== null} onClick={() => void onApprove()}>批准进入 AutoQuant 实验</button>
                    <button type="button" className="secondary" disabled={working !== null} onClick={() => void onReject()}>拒绝本次研究</button>
                  </>
                ) : null}
                {activeRun.state === "paused" ? <button type="button" disabled={working !== null} onClick={() => void onResume()}>继续运行</button> : null}
                {activeRun.state === "queued" || activeRun.state === "running" ? (
                  <button type="button" className="secondary" disabled={working !== null} onClick={() => void onCancel()}>取消任务</button>
                ) : null}
              </div>
            </div>
            <div className="agent-live-timeline" aria-label="Agent 运行轨迹">
              {timeline.length ? (
                <ol>
                  {timeline.map((entry) => (
                    <li key={entry.id}>
                      <time dateTime={entry.occurred_at}>{formatDateTime(entry.occurred_at)}</time>
                      <strong>{entry.title}</strong>
                      <p>{entry.detail}</p>
                    </li>
                  ))}
                </ol>
              ) : <p className="agent-empty-copy">任务轨迹将在后端写入节点后出现。</p>}
            </div>
          </div>
        ) : <p className="agent-empty-copy">尚未创建真实 Agent Run。</p>}
      </section>

      <section className="agent-strategy-comparison" aria-label="正式策略与影子策略对比">
        <article className="agent-strategy-column agent-formal-strategy">
          <header className="agent-strategy-header">
            <div>
              <span className="agent-strategy-kicker">当前正式策略</span>
              <h2>{model.formal.id}</h2>
              <p><span className={`agent-status-dot status-${model.formal.status}`} aria-hidden="true" />{STATUS_LABELS[model.formal.status]} · 今日决策只读取已批准版本</p>
            </div>
            <time dateTime={model.formal.updatedAt ?? undefined}>更新于 {formatDateTime(model.formal.updatedAt)}</time>
          </header>
          <MetricRow metrics={model.formal.full} />
          <dl className="agent-secondary-metrics">
            <div><dt>留出集 Sharpe</dt><dd>{formatNumber(model.formal.holdout.sharpe)}</dd></div>
            <div><dt>留出集年化</dt><dd>{formatPercent(model.formal.holdout.cagr)}</dd></div>
            <div><dt>SPY 年化</dt><dd>{formatPercent(model.formal.benchmark.cagr)}</dd></div>
            <div><dt>数据快照</dt><dd title={model.formal.snapshotId}>{model.formal.snapshotId}</dd></div>
          </dl>
          <div className="agent-equity-block">
            <div className="agent-block-label"><strong>样本外与全区间净值证据</strong><span>真实回测记录</span></div>
            <EquityCurve points={model.equity} />
          </div>
        </article>

        <article className="agent-strategy-column agent-shadow-strategy">
          <header className="agent-strategy-header">
            <div>
              <span className="agent-strategy-kicker">正式编译候选</span>
              <h2>{activeRun?.formal_strategy_version_id ?? "尚无正式候选"}</h2>
              <p><span className="agent-status-dot status-unavailable" aria-hidden="true" />真实证据已落盘，尚未激活</p>
            </div>
          </header>
          <div className="agent-shadow-empty">
            <strong>{activeRun?.report ? "固定 Judge 已保存正式研究结论" : "没有可用于比较的真实 Agent 结果"}</strong>
            <p>{activeRun?.report?.conclusion ?? "系统尚未保存经过固定 Judge 验证的正式候选，因此不会展示虚构的收益、回撤、因子构成或持仓差异。"}</p>
            <dl>
              <div><dt>Agent Run</dt><dd>{activeRun?.id ?? "未创建"}</dd></div>
              <div><dt>正式因子</dt><dd>{(activeRun?.formal_factor_version_ids ?? []).length}</dd></div>
              <div><dt>最终评估</dt><dd>{(activeRun?.formal_evaluation_ids ?? []).length}</dd></div>
              <div><dt>正式策略影响</dt><dd>无</dd></div>
            </dl>
          </div>
          {model.limitations.length ? (
            <div className="agent-real-limitations">
              <span>当前真实证据限制</span>
              <ul>{model.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
            </div>
          ) : null}
        </article>
      </section>

      <section className="agent-history-section" aria-labelledby="agent-history-title">
        <div className="agent-section-heading compact">
          <div><span>持久化记录</span><h2 id="agent-history-title">投研历史</h2></div>
          <p>默认最近 20 条；打开历史不会重新运行模型。</p>
        </div>
        {history.length ? (
          <ol className="agent-history-list">
            {history.map((run) => (
              <li key={run.id}>
                <button type="button" onClick={() => void onSelectRun(run.id)}>
                  <span>{RUN_STATE_LABELS[run.state]}</span>
                  <strong>{run.question}</strong>
                  <small>{run.completed_rounds} / {run.max_rounds} 轮 · {formatDateTime(run.updated_at)}</small>
                </button>
              </li>
            ))}
          </ol>
        ) : <p className="agent-empty-copy">还没有已保存的真实研究任务。</p>}
        {nextCursor ? <button type="button" className="agent-load-more" disabled={working !== null} onClick={() => void onLoadMore()}>加载更多</button> : null}
      </section>

      <section className="agent-gates-section" aria-labelledby="promotion-gates-title">
        <div className="agent-section-heading">
          <div><span>晋级闸门</span><h2 id="promotion-gates-title">用证据决定，不用 Agent 自评。</h2></div>
          <p>未提供的检查保持未提供；不会按通过处理。</p>
        </div>
        <ol className="agent-gate-list">
          {model.gates.map((gate, index) => <GateItem key={gate.code} gate={gate} index={index} />)}
        </ol>
      </section>

      <section className="agent-bottom-grid">
        <div className="agent-timeline" aria-labelledby="research-timeline-title">
          <div className="agent-section-heading compact">
            <div><span>研究轨迹</span><h2 id="research-timeline-title">只记录真实完成的证据。</h2></div>
          </div>
          {model.timeline.length ? (
            <ol>
              {model.timeline.map((entry) => (
                <li key={entry.id}>
                  <time dateTime={entry.occurredAt}>{formatDateTime(entry.occurredAt)}</time>
                  <strong>{entry.title}</strong>
                  <p>{entry.detail}</p>
                </li>
              ))}
            </ol>
          ) : <p className="agent-empty-copy">当前快照还没有可审计的研究记录。</p>}
        </div>

        <aside className="agent-promotion-decision" aria-labelledby="promotion-decision-title">
          <span>人工决定</span>
          <h2 id="promotion-decision-title">尚未达到晋级条件</h2>
          <p>真实影子候选、行业暴露、多重试验和持仓冲击尚未齐备。正式策略保持不变。</p>
          <div className="agent-decision-actions">
            <button type="button" disabled>进入晋级评审</button>
            <button type="button" className="secondary" disabled>保留观察</button>
          </div>
          <small>研究结果不构成收益承诺；系统不会自动下单或更改正式策略。</small>
        </aside>
      </section>
    </section>
  );
}
