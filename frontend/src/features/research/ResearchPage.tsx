import { useCallback, useEffect, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { ApiError } from "../../api/client";
import type { QuantResearchRun, QuantResearchTimelineItem } from "../../api/contracts";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";
import { AgentResearchView } from "./AgentResearchView";
import { buildAgentResearchModel } from "./agentResearchModel";
import { ExperimentLedger } from "./ExperimentLedger";
import { FactorLab } from "./FactorLab";
import { SignalJournal } from "./SignalJournal";
import { StrategyEvidencePanel } from "./StrategyEvidencePanel";

const DEFAULT_AGENT_QUESTION = "在冻结的 LIVE 数据与固定风险约束下，寻找能够改善样本外表现、且不提高最大回撤的可解释因子组合。";

const POLLED_AGENT_STATES = new Set<QuantResearchRun["state"]>(["queued", "running"]);

export function ResearchPage() {
  const api = useApi();
  const load = useCallback(async (signal: AbortSignal) => {
    const [evidence, signals, experiments, factors, backtests] = await Promise.all([
      api.strategyEvidence(signal), api.signals(signal), api.experiments(signal), api.factorStudies(signal), api.backtests(signal),
    ]);
    const mode = api.getMode();
    const liveSignals = signals.batches.filter((item) => item.mode === mode && item.strategy === "price-baseline-v2");
    const liveExperiments = experiments.items.filter((item) => item.mode === mode);
    const liveFactors = factors.items.filter((item) => item.mode === mode);
    const liveBacktests = backtests.items.filter((item) => item.mode === mode);
    const backtest = evidence.backtest_id
      ? liveBacktests.find((item) => (
        item.id === evidence.backtest_id &&
        item.snapshot_id === evidence.snapshot_id
      ))
      : undefined;
    const [equity, notes] = await Promise.all([
      backtest ? api.backtestEquity(backtest.id, signal).then((response) => response.points) : Promise.resolve([]),
      liveExperiments[0] ? api.experimentNotes(liveExperiments[0].id, signal).then((response) => response.items) : Promise.resolve([]),
    ]);
    const observatory = buildAgentResearchModel({
      evidence,
      backtests: liveBacktests,
      factors: liveFactors,
      equity,
    });
    return { evidence, signals: liveSignals, experiments: liveExperiments, factors: liveFactors, backtest, equity, notes, observatory };
  }, [api]);
  const remote = useRemote(load, [load]);
  const [activeView, setActiveView] = useState<"agent" | "records">("agent");
  const [question, setQuestion] = useState(DEFAULT_AGENT_QUESTION);
  const [maxRounds, setMaxRounds] = useState(8);
  const [includeTradingReports, setIncludeTradingReports] = useState(true);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [activeRun, setActiveRun] = useState<QuantResearchRun | null>(null);
  const [timeline, setTimeline] = useState<QuantResearchTimelineItem[]>([]);
  const [history, setHistory] = useState<QuantResearchRun[]>([]);
  const [nextHistoryCursor, setNextHistoryCursor] = useState<string | null>(null);
  const [working, setWorking] = useState<string | null>(null);

  const upsertHistory = useCallback((run: QuantResearchRun) => {
    setHistory((current) => [run, ...current.filter((item) => item.id !== run.id)]);
  }, []);

  const refreshAgentRun = useCallback(async (runId: string, signal?: AbortSignal) => {
    const [run, runTimeline] = await Promise.all([
      api.quantResearchRun(runId, signal),
      api.quantResearchTimeline(runId, signal),
    ]);
    if (signal?.aborted) return;
    setActiveRun(run);
    setTimeline(runTimeline.items);
    upsertHistory(run);
  }, [api, upsertHistory]);

  useEffect(() => {
    const controller = new AbortController();
    void api.quantResearchRuns(20, undefined, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setHistory(page.items);
      setNextHistoryCursor(page.next_cursor);
      const current = page.items.find((run) => (
        run.state === "queued" || run.state === "running" || run.state === "awaiting_approval" || run.state === "paused"
      ));
      if (current) void refreshAgentRun(current.id, controller.signal);
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      setAgentError(error instanceof ApiError ? error.message : "投研历史暂时无法读取。正式策略未受影响。");
    });
    return () => controller.abort();
  }, [api, refreshAgentRun]);

  useEffect(() => {
    if (!activeRun || !POLLED_AGENT_STATES.has(activeRun.state)) return undefined;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void refreshAgentRun(activeRun.id, controller.signal).catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setAgentError(error instanceof ApiError ? error.message : "Agent 任务状态暂时无法更新，请稍后重试。");
      });
    }, 1000);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [activeRun, refreshAgentRun]);
  const run = async (kind: "signals" | "experiment" | "factor" | "backtest") => {
    setWorking(kind);
    try {
      if (kind === "signals") await api.createSignals();
      if (kind === "experiment") await api.createExperiment("Price Baseline Review");
      if (kind === "factor") await api.createFactorStudy("momentum");
      if (kind === "backtest") await api.createBacktest();
      remote.reload();
    } finally { setWorking(null); }
  };
  const startAgentResearch = async () => {
    setWorking("create");
    setAgentError(null);
    try {
      const accepted = await api.createQuantResearchRun({
        question,
        max_rounds: maxRounds,
        include_trading_reports: includeTradingReports,
      });
      await refreshAgentRun(accepted.run_id);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "真实 Agent 研究启动失败，请检查 LIVE 数据与模型配置后重试。");
    } finally {
      setWorking(null);
    }
  };

  const decideAgentResearch = async (approved: boolean) => {
    if (!activeRun) return;
    setWorking(approved ? "approve" : "reject");
    setAgentError(null);
    try {
      await api.approveQuantResearchRun(
        activeRun.id,
        approved,
        approved ? "Approved from the research observatory." : "Rejected from the research observatory.",
      );
      await refreshAgentRun(activeRun.id);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "Agent 审批没有完成，请重试。");
    } finally {
      setWorking(null);
    }
  };

  const resumeAgentResearch = async () => {
    if (!activeRun) return;
    setWorking("resume");
    setAgentError(null);
    try {
      await api.resumeQuantResearchRun(activeRun.id);
      await refreshAgentRun(activeRun.id);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "Agent 任务恢复失败，请重试。");
    } finally {
      setWorking(null);
    }
  };

  const cancelAgentResearch = async () => {
    if (!activeRun) return;
    setWorking("cancel");
    setAgentError(null);
    try {
      await api.cancelQuantResearchRun(activeRun.id);
      await refreshAgentRun(activeRun.id);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "Agent 任务取消失败，请重试。");
    } finally {
      setWorking(null);
    }
  };

  const selectAgentRun = async (runId: string) => {
    setWorking("history");
    setAgentError(null);
    try {
      await refreshAgentRun(runId);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "投研记录暂时无法读取。");
    } finally {
      setWorking(null);
    }
  };

  const loadMoreAgentRuns = async () => {
    if (!nextHistoryCursor) return;
    setWorking("history");
    setAgentError(null);
    try {
      const page = await api.quantResearchRuns(20, nextHistoryCursor);
      setHistory((current) => {
        const known = new Set(current.map((run) => run.id));
        return [...current, ...page.items.filter((run) => !known.has(run.id))];
      });
      setNextHistoryCursor(page.next_cursor);
    } catch (error) {
      setAgentError(error instanceof ApiError ? error.message : "更多投研记录暂时无法读取。");
    } finally {
      setWorking(null);
    }
  };

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在装载研究记录" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;
  const data = remote.data;

  return (
    <main className="page-shell research-page" id="main-content">
      <div className="research-view-tabs" role="tablist" aria-label="策略研究视图">
        <button
          id="agent-research-tab"
          type="button"
          role="tab"
          aria-selected={activeView === "agent"}
          aria-controls="agent-research-panel"
          onClick={() => setActiveView("agent")}
        >
          Agent 研究
        </button>
        <button
          id="research-records-tab"
          type="button"
          role="tab"
          aria-selected={activeView === "records"}
          aria-controls="research-records-panel"
          onClick={() => setActiveView("records")}
        >
          研究记录
        </button>
      </div>

      {activeView === "agent" ? (
        <div id="agent-research-panel" role="tabpanel" aria-labelledby="agent-research-tab">
          <AgentResearchView
            model={data.observatory}
            question={question}
            maxRounds={maxRounds}
            includeTradingReports={includeTradingReports}
            working={working}
            error={agentError}
            activeRun={activeRun}
            timeline={timeline}
            history={history}
            nextCursor={nextHistoryCursor}
            onQuestionChange={setQuestion}
            onMaxRoundsChange={setMaxRounds}
            onIncludeTradingReportsChange={setIncludeTradingReports}
            onStart={startAgentResearch}
            onApprove={() => decideAgentResearch(true)}
            onReject={() => decideAgentResearch(false)}
            onResume={resumeAgentResearch}
            onCancel={cancelAgentResearch}
            onSelectRun={selectAgentRun}
            onLoadMore={loadMoreAgentRuns}
          />
        </div>
      ) : (
        <div id="research-records-panel" role="tabpanel" aria-labelledby="research-records-tab">
          <header className="page-heading research-heading"><div><p className="eyebrow">RESEARCH · REPRODUCIBLE</p><h1>让每个结论，<br />都能被复查。</h1><p className="lede">信号、数据快照、参数和结果共同锁定；先看真实决策记录，再深入实验与因子证据。</p></div><div className="research-actions"><button type="button" disabled={Boolean(working)} onClick={() => run("signals")}>{working === "signals" ? "检查中…" : "检查月末价格信号"}</button><button type="button" disabled={Boolean(working) || data.evidence.status === "blocked"} onClick={() => run("backtest")}>{working === "backtest" ? "回测中…" : "运行价格策略 V2"}</button><button type="button" disabled={Boolean(working)} onClick={() => run("factor")}>{working === "factor" ? "研究中…" : "研究动量因子"}</button><button type="button" disabled={Boolean(working)} onClick={() => run("experiment")}>{working === "experiment" ? "记录中…" : "锁定实验清单"}</button></div></header>
          <StrategyEvidencePanel evidence={data.evidence} />
          <SignalJournal batches={data.signals} />
          <ExperimentLedger experiments={data.experiments} notes={data.notes} onAddNote={(id, content) => api.addExperimentNote(id, content)} />
          <FactorLab studies={data.factors} backtest={data.backtest} equity={data.equity} />
        </div>
      )}
    </main>
  );
}
