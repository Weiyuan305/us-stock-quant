import { useCallback, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";
import { AgentResearchView } from "./AgentResearchView";
import { buildAgentResearchModel } from "./agentResearchModel";
import { ExperimentLedger } from "./ExperimentLedger";
import { FactorLab } from "./FactorLab";
import { SignalJournal } from "./SignalJournal";
import { StrategyEvidencePanel } from "./StrategyEvidencePanel";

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
  const [maxRounds, setMaxRounds] = useState(8);
  const [preflightError, setPreflightError] = useState<string | null>(null);
  const [working, setWorking] = useState<string | null>(null);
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
  const runPreflight = async () => {
    setWorking("preflight");
    setPreflightError(null);
    try {
      await api.createBacktest();
      await api.createFactorStudy("momentum");
      remote.reload();
    } catch {
      setPreflightError("真实研究前置检查未完成，请检查数据源状态后重试。");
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
            maxRounds={maxRounds}
            working={working === "preflight"}
            preflightError={preflightError}
            onMaxRoundsChange={setMaxRounds}
            onRunPreflight={runPreflight}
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
