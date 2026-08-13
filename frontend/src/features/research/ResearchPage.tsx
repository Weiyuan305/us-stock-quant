import { useCallback, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { useRemote } from "../../api/useRemote";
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
    const backtest = liveBacktests[0];
    const [equity, notes] = await Promise.all([
      backtest ? api.backtestEquity(backtest.id, signal).then((response) => response.points) : Promise.resolve([]),
      liveExperiments[0] ? api.experimentNotes(liveExperiments[0].id, signal).then((response) => response.items) : Promise.resolve([]),
    ]);
    return { evidence, signals: liveSignals, experiments: liveExperiments, factors: liveFactors, backtest, equity, notes };
  }, [api]);
  const remote = useRemote(load, [load]);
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

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在装载研究记录" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;
  const data = remote.data;

  return (
    <main className="page-shell research-page" id="main-content">
      <header className="page-heading research-heading"><div><p className="eyebrow">RESEARCH · REPRODUCIBLE</p><h1>让每个结论，<br />都能被复查。</h1><p className="lede">信号、数据快照、参数和结果共同锁定；先看真实决策记录，再深入实验与因子证据。</p></div><div className="research-actions"><button type="button" disabled={Boolean(working)} onClick={() => run("signals")}>{working === "signals" ? "检查中…" : "检查月末价格信号"}</button><button type="button" disabled={Boolean(working) || data.evidence.status === "blocked"} onClick={() => run("backtest")}>{working === "backtest" ? "回测中…" : "运行价格策略 V2"}</button><button type="button" disabled={Boolean(working)} onClick={() => run("factor")}>{working === "factor" ? "研究中…" : "研究动量因子"}</button><button type="button" disabled={Boolean(working)} onClick={() => run("experiment")}>{working === "experiment" ? "记录中…" : "锁定实验清单"}</button></div></header>
      <StrategyEvidencePanel evidence={data.evidence} />
      <SignalJournal batches={data.signals} />
      <ExperimentLedger experiments={data.experiments} notes={data.notes} onAddNote={(id, content) => api.addExperimentNote(id, content)} />
      <FactorLab studies={data.factors} backtest={data.backtest} equity={data.equity} />
    </main>
  );
}
