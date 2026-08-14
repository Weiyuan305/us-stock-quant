import { EquityCurve } from "../../components/EquityCurve";
import type {
  AgentResearchModel,
  ObservatoryGate,
  ObservatoryMetricSet,
} from "./agentResearchModel";

interface AgentResearchViewProps {
  model: AgentResearchModel;
  maxRounds: number;
  working: boolean;
  preflightError: string | null;
  onMaxRoundsChange: (rounds: number) => void;
  onRunPreflight: () => Promise<void> | void;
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
  maxRounds,
  working,
  preflightError,
  onMaxRoundsChange,
  onRunPreflight,
}: AgentResearchViewProps) {
  const evidenceAvailable = model.gates.filter((gate) => gate.state !== "unavailable").length;
  const evidencePassed = model.gates.filter((gate) => gate.state === "passed").length;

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
          <div className="agent-control-row">
            <label>
              <span>最大研究轮数</span>
              <select
                aria-label="最大研究轮数"
                value={maxRounds}
                disabled={working}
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
              disabled={working}
              onClick={() => void onRunPreflight()}
            >
              {working ? "检查中…" : "运行研究前置检查"}
            </button>
          </div>
          <p className="agent-control-note">轮数只作为未来 Agent Run 的上限；当前操作不会启动模型或改写正式策略。</p>
          {preflightError ? <p className="agent-preflight-error" role="alert">{preflightError}</p> : null}
        </div>
      </header>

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
              <span className="agent-strategy-kicker">影子候选</span>
              <h2>尚无影子候选</h2>
              <p><span className="agent-status-dot status-unavailable" aria-hidden="true" />不影响今日决策</p>
            </div>
          </header>
          <div className="agent-shadow-empty">
            <strong>没有可用于比较的真实 Agent 结果</strong>
            <p>系统尚未保存经过固定 Judge 验证的影子策略，因此不会展示候选收益、回撤、因子构成或持仓差异。</p>
            <dl>
              <div><dt>Agent Run</dt><dd>未创建</dd></div>
              <div><dt>最终留出集</dt><dd>未打开</dd></div>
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
