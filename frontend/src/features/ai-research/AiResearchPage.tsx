import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import type {
  AiResearchAnalyst,
  AiResearchResult,
  AiResearchStatus,
  Run,
} from "../../api/contracts";
import { RunProgress } from "../../components/RunProgress";
import { useApi } from "../../app/ApiProvider";

const analystOptions: Array<{ value: AiResearchAnalyst; label: string; detail: string }> = [
  { value: "market", label: "技术与市场分析", detail: "价格、趋势与技术指标" },
  { value: "social", label: "情绪分析", detail: "市场讨论与情绪线索" },
  { value: "news", label: "新闻与宏观分析", detail: "公司新闻、宏观与事件风险" },
  { value: "fundamentals", label: "基本面分析", detail: "财务质量与估值证据" },
];

const sectionLabels: Record<string, string> = {
  market_report: "市场分析",
  sentiment_report: "情绪分析",
  news_report: "新闻与宏观",
  fundamentals_report: "基本面分析",
  investment_plan: "多空研究结论",
  trader_investment_plan: "交易团队计划",
  final_trade_decision: "组合经理原始结论",
  risk_aggressive_history: "积极风险观点",
  risk_neutral_history: "中性风险观点",
  risk_conservative_history: "保守风险观点",
  risk_judge_decision: "风险团队结论",
};

function todayInputValue(): string {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 10);
}

const HANDOFF_SYMBOL_PATTERN = /^[A-Za-z0-9.-]{1,16}$/;

function initialTickerValue(): string {
  const requested = new URLSearchParams(window.location.search).get("symbol")?.trim() ?? "";
  return HANDOFF_SYMBOL_PATTERN.test(requested) ? requested.toUpperCase() : "AAPL";
}

function waitForNextPoll(signal?: AbortSignal): Promise<boolean> {
  if (signal?.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    const finish = (continuePolling: boolean) => {
      window.clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      resolve(continuePolling);
    };
    const timer = window.setTimeout(() => finish(true), 750);
    const abort = () => finish(false);
    signal?.addEventListener("abort", abort, { once: true });
  });
}

export function AiResearchPage() {
  const api = useApi();
  const [today] = useState(todayInputValue);
  const [status, setStatus] = useState<AiResearchStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [ticker, setTicker] = useState(initialTickerValue);
  const [analysisDate, setAnalysisDate] = useState(today);
  const [depth, setDepth] = useState(1);
  const [analysts, setAnalysts] = useState<AiResearchAnalyst[]>(analystOptions.map(({ value }) => value));
  const [run, setRun] = useState<Run | null>(null);
  const [result, setResult] = useState<AiResearchResult | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const activeMonitor = useRef<AbortController | null>(null);
  const working = run?.state === "queued" || run?.state === "running";

  const monitorRun = useCallback(async (initialRun: Run, signal?: AbortSignal) => {
    let nextRun = initialRun;
    setRun(nextRun);
    for (;;) {
      if (signal?.aborted) return;
      if (nextRun.state === "failed") return;
      if (nextRun.state === "succeeded") {
        if (!nextRun.result_id) throw new Error("分析完成但没有生成报告编号");
        const loaded = await api.aiResearchResult(nextRun.result_id, signal);
        if (!signal?.aborted) setResult(loaded);
        return;
      }
      nextRun = await api.run(initialRun.id);
      if (signal?.aborted) return;
      setRun(nextRun);
      if (nextRun.state === "queued" || nextRun.state === "running") {
        if (!(await waitForNextPoll(signal))) return;
      }
    }
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    api.aiResearchStatus(controller.signal).then(setStatus, (error: unknown) => {
      if (!controller.signal.aborted) setStatusError(error instanceof Error ? error.message : "无法读取引擎状态");
    });
    return () => controller.abort();
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    activeMonitor.current = controller;
    api.aiResearchRuns(20, undefined, controller.signal).then(({ items }) => {
      const latest = items[0];
      if (!latest || controller.signal.aborted) return;
      setRunError(null);
      void monitorRun(latest, controller.signal).catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setRunError(error instanceof Error ? error.message : "无法恢复最近的 AI 投研任务");
        }
      });
    }, (error: unknown) => {
      if (!controller.signal.aborted) {
        setRunError(error instanceof Error ? error.message : "无法恢复最近的 AI 投研任务");
      }
    });
    return () => {
      controller.abort();
      if (activeMonitor.current === controller) activeMonitor.current = null;
    };
  }, [api, monitorRun]);

  useEffect(() => () => activeMonitor.current?.abort(), []);

  const toggleAnalyst = (analyst: AiResearchAnalyst) => {
    setAnalysts((current) => current.includes(analyst)
      ? current.filter((item) => item !== analyst)
      : [...current, analyst]);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!status?.environment_ready || working || analysts.length === 0) return;
    setRunError(null);
    setResult(null);
    activeMonitor.current?.abort();
    const controller = new AbortController();
    activeMonitor.current = controller;
    try {
      const accepted = await api.startAiResearch({
        ticker: ticker.trim().toUpperCase(),
        analysis_date: analysisDate,
        depth,
        analysts,
      });
      const nextRun: Run = {
        id: accepted.run_id,
        kind: "ai_single_stock",
        state: "queued",
        progress: 0,
      };
      await monitorRun(nextRun, controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        setRunError(error instanceof Error ? error.message : "TradingAgents 分析失败");
      }
    } finally {
      if (activeMonitor.current === controller) activeMonitor.current = null;
    }
  };

  return (
    <main className="page-shell ai-research-page" id="main-content">
      <header className="page-heading ai-research-heading">
        <div>
          <p className="eyebrow">TRADINGAGENTS · SINGLE STOCK</p>
          <h1>让多组观点，<br />充分辩论一只股票。</h1>
          <p className="lede">调用 TradingAgents 原生多智能体流程，汇总市场、情绪、新闻、基本面与风险观点；结果独立于 Northstar 量化评分。</p>
        </div>
      </header>

      <section className={`ai-engine-status ${status?.environment_ready ? "engine-ready" : "engine-not-ready"}`} aria-labelledby="engine-status-heading">
        <span className="engine-status-dot" aria-hidden="true" />
        <div>
          <p className="section-kicker">ENGINE STATUS</p>
          <h2 id="engine-status-heading">{status?.environment_ready ? "原生引擎可启动" : statusError ? "无法确认引擎状态" : "正在检查原生引擎"}</h2>
          <p>{status?.message ?? statusError ?? "正在读取 TradingAgents 独立环境…"}</p>
          {status && <small>TradingAgents {status.upstream_version} · {status.upstream_commit.slice(0, 8)}</small>}
        </div>
      </section>

      <section className="ai-workspace" aria-labelledby="ai-form-heading">
        <form className="ai-analysis-form" onSubmit={submit}>
          <div className="section-heading">
            <div><p className="section-kicker">01 · ANALYSIS INPUT</p><h2 id="ai-form-heading">个股研究设置</h2></div>
            <p>模型与密钥由 TradingAgents 原生环境管理，不会通过此页面传输。</p>
          </div>
          <div className="ai-primary-fields">
            <label>股票代码<input aria-label="股票代码" value={ticker} maxLength={16} required pattern="[A-Za-z0-9.-]+" onChange={(event) => setTicker(event.target.value)} onBlur={() => setTicker((value) => value.trim().toUpperCase())} /></label>
            <label>分析日期<input aria-label="分析日期" type="date" value={analysisDate} max={today} required onChange={(event) => setAnalysisDate(event.target.value)} /></label>
            <label>研究深度<select aria-label="研究深度" value={depth} onChange={(event) => setDepth(Number(event.target.value))}><option value="1">快速 · 1 轮</option><option value="2">标准 · 2 轮</option><option value="3">深入 · 3 轮</option></select></label>
          </div>
          <fieldset className="ai-analyst-grid">
            <legend>参与分析师</legend>
            {analystOptions.map((option) => (
              <label key={option.value}>
                <input aria-label={option.label} type="checkbox" checked={analysts.includes(option.value)} onChange={() => toggleAnalyst(option.value)} />
                <span><strong>{option.label}</strong><small>{option.detail}</small></span>
              </label>
            ))}
          </fieldset>
          {analysts.length === 0 && <p className="ai-inline-error" role="alert">至少选择一位分析师。</p>}
          <button className="ai-submit" type="submit" disabled={!status?.environment_ready || working || analysts.length === 0}>{working ? "分析运行中…" : "开始 AI 分析"}</button>
          <p className="ai-disclaimer">AI 输出仅供研究参考，不是交易指令；它不会改变筛股排名、目标仓位或自动执行交易。</p>
        </form>

        <div className="ai-run-column" aria-live="polite">
          {run && <RunProgress run={run} />}
          {runError && <div className="ai-run-error" role="alert"><strong>分析未完成</strong><p>{runError}</p></div>}
          {!run && !result && <div className="ai-empty-result"><span aria-hidden="true">◎</span><h2>等待第一次分析</h2><p>建议先用 1 轮研究熟悉报告结构；完整流程会调用多个模型与数据工具，需要一定时间。</p></div>}
        </div>
      </section>

      {result && <AiResearchReport result={result} />}
    </main>
  );
}

function AiResearchReport({ result }: { result: AiResearchResult }) {
  return (
    <section className="ai-report" aria-labelledby="ai-report-heading">
      <header>
        <div><p className="section-kicker">02 · PORTFOLIO DECISION</p><h2 id="ai-report-heading">组合经理结论</h2><p>{result.ticker} · {result.analysis_date} · 深度 {result.depth}</p></div>
        <span className="ai-signal">{result.signal}</span>
      </header>
      <pre className="ai-final-decision">{result.final_decision}</pre>
      <div className="ai-native-sections">
        {Object.entries(result.sections).map(([key, content]) => (
          <details key={key} open={key === "market_report" || key === "news_report"}>
            <summary>{sectionLabels[key] ?? key}</summary>
            <pre>{content}</pre>
          </details>
        ))}
        <details className="ai-complete-report">
          <summary>原生完整报告</summary>
          <pre>{result.complete_report}</pre>
        </details>
      </div>
      <footer>研究参考，不是交易指令。TradingAgents 结果具有非确定性，应与量化证据和风险约束分开复核。</footer>
    </section>
  );
}
