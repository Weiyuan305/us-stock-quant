import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import type {
  AiResearchAnalyst,
  AiResearchHistoryItem,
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

const historyStateLabels: Record<AiResearchHistoryItem["state"], string> = {
  queued: "等待执行",
  running: "分析中",
  succeeded: "已完成",
  failed: "失败",
};

function historyStateLabel(item: AiResearchHistoryItem): string {
  if (item.state === "succeeded" && item.summary === null) return "报告不可读取";
  return historyStateLabels[item.state];
}

const aiErrorLabels: Record<string, string> = {
  ai_research_configuration_error: "模型配置错误",
  ai_research_authentication_error: "模型认证失败",
  ai_research_rate_limited: "模型限流或额度保护",
  ai_research_provider_unavailable: "模型服务或网络不可用",
  ai_research_data_error: "行情或新闻数据失败",
  ai_research_model_error: "模型协议不兼容",
  ai_research_timeout: "分析运行超时",
  ai_research_interrupted: "任务被中断",
  ai_research_failed: "旧版失败 · 原因未记录",
};

function aiErrorLabel(code: string): string {
  return aiErrorLabels[code] ?? "分析执行失败";
}

function formatHistoryTime(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function mergeHistory(
  current: AiResearchHistoryItem[],
  incoming: AiResearchHistoryItem[],
): AiResearchHistoryItem[] {
  const merged = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) merged.set(item.id, item);
  return [...merged.values()];
}

function resultSummary(result: AiResearchResult): AiResearchHistoryItem["summary"] {
  return {
    ticker: result.ticker,
    analysis_date: result.analysis_date,
    depth: result.depth,
    analysts: result.analysts,
    signal: result.signal,
  };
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
  const [historyItems, setHistoryItems] = useState<AiResearchHistoryItem[]>([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyLoadingMore, setHistoryLoadingMore] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [nextHistoryCursor, setNextHistoryCursor] = useState<string | null>(null);
  const [selectedResultId, setSelectedResultId] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const activeMonitor = useRef<AbortController | null>(null);
  const historyRequest = useRef<AbortController | null>(null);
  const reportRequest = useRef<AbortController | null>(null);
  const working = run?.state === "queued" || run?.state === "running";

  const updateHistoryRun = useCallback((nextRun: Run, loaded?: AiResearchResult) => {
    setHistoryItems((current) => current.map((item) => item.id === nextRun.id
      ? {
        ...item,
        state: nextRun.state,
        progress: nextRun.progress,
        result_id: nextRun.result_id ?? null,
        error: nextRun.error ?? null,
        summary: loaded ? resultSummary(loaded) : item.summary,
        updated_at: new Date().toISOString(),
      }
      : item));
  }, []);

  const monitorRun = useCallback(async (initialRun: Run, signal?: AbortSignal) => {
    let nextRun = initialRun;
    setRun(nextRun);
    updateHistoryRun(nextRun);
    for (;;) {
      if (signal?.aborted) return;
      if (nextRun.state === "failed") return;
      if (nextRun.state === "succeeded") {
        if (!nextRun.result_id) throw new Error("分析完成但没有生成报告编号");
        const loaded = await api.aiResearchResult(nextRun.result_id, signal);
        if (!signal?.aborted) {
          setResult(loaded);
          setSelectedResultId(loaded.result_id);
          setReportError(null);
          updateHistoryRun(nextRun, loaded);
        }
        return;
      }
      nextRun = await api.run(initialRun.id);
      if (signal?.aborted) return;
      setRun(nextRun);
      updateHistoryRun(nextRun);
      if (nextRun.state === "queued" || nextRun.state === "running") {
        if (!(await waitForNextPoll(signal))) return;
      }
    }
  }, [api, updateHistoryRun]);

  useEffect(() => {
    const controller = new AbortController();
    api.aiResearchStatus(controller.signal).then(setStatus, (error: unknown) => {
      if (!controller.signal.aborted) setStatusError(error instanceof Error ? error.message : "无法读取引擎状态");
    });
    return () => controller.abort();
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    historyRequest.current = controller;
    setHistoryLoading(true);
    api.aiResearchRuns(20, undefined, controller.signal).then(({ items, next_cursor }) => {
      if (controller.signal.aborted) return;
      setHistoryItems(items);
      setNextHistoryCursor(next_cursor);
      setHistoryError(null);
      setHistoryLoading(false);
      const latest = items[0];
      if (!latest) return;
      setRunError(null);
      if (latest.state === "failed") {
        setRun(null);
        return;
      }
      if (latest.state === "succeeded" && latest.summary === null) {
        setRun(latest);
        return;
      }
      const monitorController = new AbortController();
      activeMonitor.current?.abort();
      activeMonitor.current = monitorController;
      void monitorRun(latest, monitorController.signal).catch((error: unknown) => {
        if (!monitorController.signal.aborted) {
          setRunError(error instanceof Error ? error.message : "无法恢复最近的 AI 投研任务");
        }
      }).finally(() => {
        if (activeMonitor.current === monitorController) activeMonitor.current = null;
      });
    }, (error: unknown) => {
      if (!controller.signal.aborted) {
        setHistoryError(error instanceof Error ? error.message : "无法读取投研历史");
        setHistoryLoading(false);
      }
    });
    return () => {
      controller.abort();
      if (historyRequest.current === controller) historyRequest.current = null;
    };
  }, [api, monitorRun]);

  useEffect(() => () => {
    activeMonitor.current?.abort();
    historyRequest.current?.abort();
    reportRequest.current?.abort();
  }, []);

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
    setSelectedResultId(null);
    setReportError(null);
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
      const now = new Date().toISOString();
      setHistoryItems((current) => [{
        ...nextRun,
        kind: "ai_single_stock",
        result_id: null,
        error: null,
        created_at: now,
        updated_at: now,
        request: {
          ticker: ticker.trim().toUpperCase(),
          analysis_date: analysisDate,
          depth,
          analysts: [...analysts],
        },
        summary: null,
      }, ...current.filter((item) => item.id !== nextRun.id)]);
      await monitorRun(nextRun, controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        setRunError(error instanceof Error ? error.message : "TradingAgents 分析失败");
      }
    } finally {
      if (activeMonitor.current === controller) activeMonitor.current = null;
    }
  };

  const loadMoreHistory = async () => {
    if (!nextHistoryCursor || historyLoadingMore) return;
    historyRequest.current?.abort();
    const controller = new AbortController();
    historyRequest.current = controller;
    setHistoryLoadingMore(true);
    setHistoryError(null);
    try {
      const page = await api.aiResearchRuns(20, nextHistoryCursor, controller.signal);
      if (controller.signal.aborted) return;
      setHistoryItems((current) => mergeHistory(current, page.items));
      setNextHistoryCursor(page.next_cursor);
    } catch (error) {
      if (!controller.signal.aborted) {
        setHistoryError(error instanceof Error ? error.message : "无法加载更多投研历史");
      }
    } finally {
      if (!controller.signal.aborted) setHistoryLoadingMore(false);
      if (historyRequest.current === controller) historyRequest.current = null;
    }
  };

  const retryHistory = () => {
    historyRequest.current?.abort();
    const controller = new AbortController();
    historyRequest.current = controller;
    setHistoryLoading(true);
    setHistoryError(null);
    void api.aiResearchRuns(20, undefined, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setHistoryItems(page.items);
      setNextHistoryCursor(page.next_cursor);
      setHistoryLoading(false);
    }, (error: unknown) => {
      if (!controller.signal.aborted) {
        setHistoryError(error instanceof Error ? error.message : "无法读取投研历史");
        setHistoryLoading(false);
      }
    }).finally(() => {
      if (historyRequest.current === controller) historyRequest.current = null;
    });
  };

  const openHistoryReport = async (item: AiResearchHistoryItem) => {
    if (item.state !== "succeeded" || item.summary === null || !item.result_id) return;
    reportRequest.current?.abort();
    const controller = new AbortController();
    reportRequest.current = controller;
    setReportError(null);
    try {
      const loaded = await api.aiResearchResult(item.result_id, controller.signal);
      if (controller.signal.aborted) return;
      setResult(loaded);
      setSelectedResultId(loaded.result_id);
    } catch (error) {
      if (!controller.signal.aborted) {
        setReportError(error instanceof Error ? error.message : "无法读取这份投研报告");
      }
    } finally {
      if (reportRequest.current === controller) reportRequest.current = null;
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
          {status?.environment_ready && status.provider && status.quick_model && status.deep_model && (
            <p className="ai-engine-configuration">{status.provider} · {status.quick_model} / {status.deep_model}</p>
          )}
          {status && <small>TradingAgents {status.upstream_version} · {status.upstream_commit.slice(0, 8)}</small>}
        </div>
      </section>

      <section className="ai-workspace" aria-labelledby="ai-form-heading">
        <form className="ai-analysis-form" onSubmit={submit}>
          <div className="section-heading">
            <div><p className="section-kicker">01 · ANALYSIS INPUT</p><h2 id="ai-form-heading">个股研究设置</h2></div>
            <p>模型与 API Key 在“本机设置 → 模型服务”统一管理，供新闻分析与 Agent 投研共用。</p>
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

      <section className="ai-history" aria-labelledby="ai-history-heading">
        <header className="ai-history-heading">
          <div>
            <p className="section-kicker">02 · RESEARCH HISTORY</p>
            <h2 id="ai-history-heading">投研历史</h2>
          </div>
          <p>报告保存在本机，列表默认读取最近 20 条。</p>
        </header>

        {historyLoading && historyItems.length === 0 && <p className="ai-history-empty">正在读取投研历史…</p>}
        {!historyLoading && historyItems.length === 0 && !historyError && (
          <div className="ai-history-empty"><strong>还没有投研记录</strong><p>运行第一次分析后，报告会出现在这里。</p></div>
        )}
        {historyItems.length > 0 && (
          <div className="ai-history-list" role="list">
            {historyItems.map((item) => {
              const summary = item.summary;
              const identity = summary ?? item.request;
              const stateLabel = historyStateLabel(item);
              const canOpen = item.state === "succeeded" && summary !== null && Boolean(item.result_id);
              return (
                <article
                  key={item.id}
                  className={`ai-history-row${item.result_id === selectedResultId ? " is-selected" : ""}`}
                  role="listitem"
                  aria-label={`${identity?.ticker ?? "未记录标的"} · ${stateLabel}`}
                  aria-current={item.result_id === selectedResultId ? "true" : undefined}
                >
                  <div className="ai-history-identity">
                    <strong>{identity?.ticker ?? "未记录标的"}</strong>
                    <span>{summary?.signal ?? formatHistoryTime(item.created_at)}</span>
                  </div>
                  <div className="ai-history-meta">
                    <span>{identity?.analysis_date ?? formatHistoryTime(item.created_at)}</span>
                    {identity && <span>深度 {identity.depth}</span>}
                  </div>
                  <span className={`ai-history-state state-${item.state}`}>{stateLabel}</span>
                  {canOpen
                    ? <button type="button" onClick={() => void openHistoryReport(item)} aria-label={`查看 ${summary.ticker} 报告`}>查看报告</button>
                    : <span className="ai-history-no-action">—</span>}
                  {item.state === "failed" && item.error && (
                    <div className="ai-history-failure">
                      <strong>{aiErrorLabel(item.error.code)}</strong>
                      <span>{item.error.message}</span>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}

        {historyError && <p className="ai-history-error" role="alert">{historyError}</p>}
        {nextHistoryCursor && (
          <button className="ai-history-more" type="button" disabled={historyLoadingMore} onClick={() => void loadMoreHistory()}>
            {historyLoadingMore ? "正在加载…" : historyError ? "重试加载" : "加载更多"}
          </button>
        )}
        {!nextHistoryCursor && historyError && historyItems.length === 0 && (
          <button className="ai-history-more" type="button" disabled={historyLoading} onClick={retryHistory}>
            {historyLoading ? "正在重试…" : "重试历史"}
          </button>
        )}
      </section>

      {reportError && <div className="ai-report-load-error" role="alert"><strong>报告读取失败</strong><p>{reportError}</p></div>}

      {result && <AiResearchReport result={result} />}
    </main>
  );
}

function AiResearchReport({ result }: { result: AiResearchResult }) {
  return (
    <section className="ai-report" aria-labelledby="ai-report-heading">
      <header>
        <div><p className="section-kicker">03 · PORTFOLIO DECISION</p><h2 id="ai-report-heading">组合经理结论</h2><p>{result.ticker} · {result.analysis_date} · 深度 {result.depth}</p></div>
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
