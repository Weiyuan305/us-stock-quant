import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { useApi } from "../../app/ApiProvider";
import type {
  QuantResearchRun,
  ResearchOverview as ResearchOverviewData,
  StrategyVersionSummary,
} from "../../api/contracts";
import { CapitalReferencePanel } from "./CapitalReferencePanel";

const DEFAULT_QUESTION = "验证价格、质量与文本因子组合的样本外稳定性，并保持固定风险上限。";
const GATE_GROUPS = [
  "数据历史",
  "字段覆盖",
  "横截面预测",
  "方向一致性",
  "分段稳健性",
  "因子独立性",
  "组合增益",
  "多重试验校正",
] as const;

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "时间不可用";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function StrategyCard({ value, formal }: { value?: StrategyVersionSummary; formal: boolean }) {
  const reference = formal && value?.status === "reference";
  return (
    <article className={formal ? "research-strategy-card formal" : "research-strategy-card"}>
      <div className="research-card-label">{reference ? "当前参考基线" : formal ? "当前正式" : "最新候选"}</div>
      {value ? (
        <>
          <strong>{value.id}</strong>
          <p>{value.target_size} 只 · {value.rebalance_rule} · {value.status}</p>
          <span className={`research-state state-${value.status}`}>
            {reference ? "仅用于研究比较" : formal ? "已用于 LIVE 决策" : value.activation_eligible ? "具备申请条件" : "仍需验证"}
          </span>
        </>
      ) : (
        <p>当前没有可展示的{formal ? "正式" : "候选"}策略。</p>
      )}
    </article>
  );
}

interface AgentSheetProps {
  onClose: () => void;
  onCreated: (runId: string) => void;
}

function AgentResearchSheet({ onClose, onCreated }: AgentSheetProps) {
  const api = useApi();
  const dialogRef = useRef<HTMLDivElement>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const [question, setQuestion] = useState(DEFAULT_QUESTION);
  const [rounds, setRounds] = useState(8);
  const [reports, setReports] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    questionRef.current?.focus();
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const focusable = Array.from(
      dialogRef.current?.querySelectorAll<HTMLElement>(
        "textarea, select, input, button:not([disabled])",
      ) ?? [],
    );
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable.at(-1)!;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setWorking(true);
    setError(false);
    try {
      const accepted = await api.createQuantResearchRun({
        question: question.trim(),
        max_rounds: rounds,
        include_trading_reports: reports,
      });
      onCreated(accepted.run_id);
      onClose();
    } catch {
      setError(true);
    } finally {
      setWorking(false);
    }
  };

  return (
    <div className="research-sheet-backdrop">
      <div
        ref={dialogRef}
        className="research-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="agent-sheet-title"
        onKeyDown={onKeyDown}
      >
        <header>
          <div><span>AGENT RUN</span><h2 id="agent-sheet-title">新建 Agent 研究</h2></div>
          <button type="button" className="icon-button" aria-label="关闭" onClick={onClose}>×</button>
        </header>
        <form onSubmit={(event) => void submit(event)}>
          <label>
            <span>研究目标</span>
            <textarea
              ref={questionRef}
              value={question}
              minLength={8}
              maxLength={2000}
              onChange={(event) => setQuestion(event.target.value)}
            />
          </label>
          <label>
            <span>最大轮数</span>
            <select value={rounds} onChange={(event) => setRounds(Number(event.target.value))}>
              {Array.from({ length: 18 }, (_, index) => index + 3).map((value) => (
                <option key={value} value={value}>{value} 轮</option>
              ))}
            </select>
          </label>
          <label className="research-check-row">
            <input
              type="checkbox"
              checked={reports}
              onChange={(event) => setReports(event.target.checked)}
            />
            <span>纳入已保存的 TradingAgents 报告</span>
          </label>
          <p className="research-sheet-note">
            Agent 只能读取开发区间与已保存报告；最终 252 个交易日由独立 Judge 隔离。
          </p>
          {error ? <p role="alert">Agent 研究任务未创建。正式策略与既有证据没有变化。</p> : null}
          <footer>
            <button type="button" className="secondary-button" onClick={onClose}>取消</button>
            <button
              type="submit"
              className="primary-button"
              disabled={working || question.trim().length < 8}
            >
              {working ? "正在创建…" : "创建研究任务"}
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}

export function ResearchOverview() {
  const api = useApi();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [overview, setOverview] = useState<ResearchOverviewData | null>(null);
  const [runs, setRuns] = useState<QuantResearchRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [createdRun, setCreatedRun] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    void Promise.all([
      api.researchOverview(controller.signal),
      api.quantResearchRuns(20, undefined, controller.signal),
    ]).then(([nextOverview, history]) => {
      if (controller.signal.aborted) return;
      setOverview(nextOverview);
      setRuns(history.items);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api]);

  const closeSheet = () => {
    setSheetOpen(false);
    queueMicrotask(() => triggerRef.current?.focus());
  };
  const formal = overview?.strategies.find(
    (item) => item.id === overview.active_strategy.strategy_version_id,
  );
  const candidate = overview?.strategies.find((item) => item.id !== formal?.id);
  const referenceActive = formal?.status === "reference";
  const gateStates = [
    ...(candidate?.gates ?? []),
    ...(overview?.factors.flatMap((item) => item.latest_evaluation?.gates ?? []) ?? []),
  ];
  const capitalRun = runs.find(
    (run) => run.state === "succeeded" && run.formal_strategy_version_id && run.context,
  );
  const capitalAuthority = capitalRun?.formal_strategy_version_id && capitalRun.context
    ? {
        strategy_version_id: capitalRun.formal_strategy_version_id,
        context_snapshot_id: capitalRun.context.id,
      }
    : null;

  return (
    <section className="research-domain" aria-labelledby="research-overview-title">
      <header className="research-domain-heading">
        <div><span>01 · AUTHORITY</span><h2 id="research-overview-title">研究总览</h2></div>
        <button
          ref={triggerRef}
          type="button"
          className="primary-button"
          onClick={() => setSheetOpen(true)}
        >
          新建 Agent 研究
        </button>
      </header>
      {loading ? <p className="research-loading">正在读取正式研究证据</p> : null}
      {error ? (
        <p className="research-inline-error" role="alert">
          研究总览暂时不可用。当前正式策略不会因此改变。
        </p>
      ) : null}
      {overview ? (
        <div className="research-overview-stack">
          <section aria-labelledby="overview-strategy-title">
            <div className="research-section-title"><span>1</span><h3 id="overview-strategy-title">{referenceActive ? "参考基线与候选" : "正式与候选"}</h3></div>
            <div className="research-strategy-pair">
              <StrategyCard value={formal} formal />
              <StrategyCard value={candidate} formal={false} />
            </div>
          </section>
          <section aria-labelledby="overview-capital-title">
            <div className="research-section-title"><span>2</span><h3 id="overview-capital-title">资本参考资格</h3></div>
            <CapitalReferencePanel authority={capitalAuthority} />
          </section>
          <section aria-labelledby="overview-agent-title">
            <div className="research-section-title"><span>3</span><h3 id="overview-agent-title">Agent Run</h3></div>
            {createdRun ? <p className="research-success-note">已创建 {createdRun}，正在进入持久化运行队列。</p> : null}
            <div className="research-run-strip">
              {runs.slice(0, 3).map((run) => (
                <article key={run.id}>
                  <span>{run.state}</span><strong>{run.question}</strong>
                  <small>{run.completed_rounds} / {run.max_rounds} 轮 · {formatTime(run.updated_at)}</small>
                </article>
              ))}
              {!runs.length ? <p>尚无 Agent 研究记录。</p> : null}
            </div>
          </section>
          <section aria-labelledby="overview-gates-title">
            <div className="research-section-title"><span>4</span><h3 id="overview-gates-title">八组晋级门槛</h3></div>
            <div className="research-gate-groups">
              {GATE_GROUPS.map((label, index) => {
                const slice = gateStates.filter((_, gateIndex) => gateIndex % 8 === index);
                const failed = slice.some((gate) => gate.state === "failed");
                return (
                  <article key={label} data-testid="gate-group">
                    <span>{String(index + 1).padStart(2, "0")}</span>
                    <strong>{label}</strong>
                    <small>{slice.length ? failed ? "存在阻断" : "已有证据" : "等待证据"}</small>
                  </article>
                );
              })}
            </div>
          </section>
          <section aria-labelledby="overview-experiments-title">
            <div className="research-section-title"><span>5</span><h3 id="overview-experiments-title">最近实验</h3></div>
            <ol className="research-experiment-list">
              {runs.slice(0, 5).map((run) => (
                <li key={run.id}><code>{run.id}</code><span>{run.current_node}</span><time>{formatTime(run.created_at)}</time></li>
              ))}
            </ol>
          </section>
          <section aria-labelledby="overview-activation-title">
            <div className="research-section-title"><span>6</span><h3 id="overview-activation-title">启用与回滚</h3></div>
            <div className="research-activation-state">
              <div><span>Active pointer</span><strong>{overview.active_strategy.strategy_version_id}</strong></div>
              <div><span>Lock version</span><strong>{overview.active_strategy.lock_version}</strong></div>
              <div><span>待生效请求</span><strong>{overview.pending_activation?.id ?? "无"}</strong></div>
            </div>
          </section>
        </div>
      ) : null}
      {sheetOpen ? <AgentResearchSheet onClose={closeSheet} onCreated={setCreatedRun} /> : null}
    </section>
  );
}
