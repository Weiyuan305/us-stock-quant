import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApiClient } from "../../api/client";
import type { AiResearchHistoryItem, AiResearchResult } from "../../api/contracts";
import { ApiProvider } from "../../app/ApiProvider";
import { AiResearchPage } from "./AiResearchPage";

const readyStatus = {
  source_installed: true,
  environment_ready: true,
  upstream_version: "0.3.1",
  upstream_commit: "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
  message: "TradingAgents 独立环境已就绪",
  provider: "openai_compatible",
  quick_model: "quick/model",
  deep_model: "deep/model",
  error_code: null,
};

const emptyHistory = { items: [], next_cursor: null };

function historyItem(
  overrides: Partial<AiResearchHistoryItem> = {},
): AiResearchHistoryItem {
  return {
    id: "run-history-aapl",
    kind: "ai_single_stock",
    state: "succeeded",
    progress: 1,
    result_id: "ai-11111111111111111111111111111111",
    error: null,
    created_at: "2026-08-11T01:00:00Z",
    updated_at: "2026-08-11T01:15:00Z",
    request: {
      ticker: "AAPL",
      analysis_date: "2026-08-10",
      depth: 1,
      analysts: ["market", "news"],
    },
    summary: {
      ticker: "AAPL",
      analysis_date: "2026-08-10",
      depth: 1,
      analysts: ["market", "news"],
      signal: "Underweight",
    },
    ...overrides,
  };
}

function researchResult(
  overrides: Partial<AiResearchResult> = {},
): AiResearchResult {
  return {
    result_id: "ai-11111111111111111111111111111111",
    ticker: "AAPL",
    analysis_date: "2026-08-10",
    depth: 1,
    analysts: ["market", "news"],
    signal: "Underweight",
    final_decision: "Current AAPL decision",
    sections: { market_report: "AAPL market evidence" },
    complete_report: "# AAPL report",
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/ai-research");
});

it("shows the truthful unavailable state and never pretends analysis can run", async () => {
  const client = {
    aiResearchStatus: async () => ({ ...readyStatus, environment_ready: false, message: "独立环境尚未安装" }),
    aiResearchRuns: async () => emptyHistory,
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  expect(await screen.findByText("独立环境尚未安装")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "开始 AI 分析" })).toBeDisabled();
  expect(screen.getByText(/模型与密钥由 TradingAgents 原生环境管理/)).toBeInTheDocument();
});

it("shows the exact configured provider and model pair after truthful preflight", async () => {
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => emptyHistory,
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  expect(await screen.findByText("openai_compatible · quick/model / deep/model")).toBeInTheDocument();
});

it("submits one stock then renders the portfolio decision before native reports", async () => {
  const user = userEvent.setup();
  const startAiResearch = vi.fn(async () => ({ run_id: "run-ai-1", state: "queued" as const }));
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => emptyHistory,
    startAiResearch,
    run: async () => ({ id: "run-ai-1", kind: "ai_single_stock", state: "succeeded" as const, progress: 1, result_id: "ai-11111111111111111111111111111111" }),
    aiResearchResult: async () => ({
      result_id: "ai-11111111111111111111111111111111",
      ticker: "NVDA",
      analysis_date: "2026-08-06",
      depth: 2,
      analysts: ["market", "news"] as const,
      signal: "Overweight",
      final_decision: "**Rating**: Overweight\n\nEvidence-led decision",
      sections: {
        market_report: "Market evidence",
        news_report: "News evidence",
        risk_judge_decision: "Risk-balanced conclusion",
      },
      complete_report: "# Trading Analysis Report: NVDA",
    }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);
  await screen.findByText("TradingAgents 独立环境已就绪");
  await user.clear(screen.getByLabelText("股票代码"));
  await user.type(screen.getByLabelText("股票代码"), "nvda");
  await user.clear(screen.getByLabelText("分析日期"));
  await user.type(screen.getByLabelText("分析日期"), "2026-08-06");
  await user.selectOptions(screen.getByLabelText("研究深度"), "2");
  await user.click(screen.getByRole("checkbox", { name: "情绪分析" }));
  await user.click(screen.getByRole("checkbox", { name: "基本面分析" }));
  await user.click(screen.getByRole("button", { name: "开始 AI 分析" }));

  expect(await screen.findByText("Overweight", { selector: ".ai-signal" })).toBeInTheDocument();
  expect(startAiResearch).toHaveBeenCalledWith({
    ticker: "NVDA",
    analysis_date: "2026-08-06",
    depth: 2,
    analysts: ["market", "news"],
  });
  const decisionHeading = screen.getByRole("heading", { name: "组合经理结论" });
  const marketReport = screen.getByText("市场分析", { selector: "summary" });
  expect(decisionHeading.compareDocumentPosition(marketReport) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByText("Market evidence")).toBeInTheDocument();
  expect(screen.getByText("News evidence")).toBeInTheDocument();
  expect(screen.getAllByText(/研究参考，不是交易指令/)).toHaveLength(2);
  expect(screen.getByText("原生完整报告")).toBeInTheDocument();
  const history = screen.getByRole("region", { name: "投研历史" });
  expect(within(history).getByText("NVDA")).toBeInTheDocument();
  expect(within(history).getByText("已完成")).toBeInTheDocument();
  expect(within(history).getByRole("listitem", { name: /NVDA/ })).toHaveAttribute("aria-current", "true");
});

it("restores the latest running task after remount and loads its completed report", async () => {
  const aiResearchRuns = vi.fn(async () => ({
    items: [{
      id: "run-restored",
      kind: "ai_single_stock",
      state: "running" as const,
      progress: 0.1,
      result_id: null,
      error: null,
      created_at: "2026-08-11T01:00:00Z",
      updated_at: "2026-08-11T01:01:00Z",
      summary: null,
    }],
    next_cursor: null,
  }));
  const run = vi.fn(async () => ({
    id: "run-restored",
    kind: "ai_single_stock",
    state: "succeeded" as const,
    progress: 1,
    result_id: "ai-22222222222222222222222222222222",
    error: null,
  }));
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns,
    run,
    aiResearchResult: async () => ({
      result_id: "ai-22222222222222222222222222222222",
      ticker: "AAPL",
      analysis_date: "2026-08-10",
      depth: 1,
      analysts: ["market", "social", "news", "fundamentals"] as const,
      signal: "Hold",
      final_decision: "Recovered decision",
      sections: { market_report: "Recovered market evidence" },
      complete_report: "# Recovered report",
    }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  expect(await screen.findByText("Recovered decision")).toBeInTheDocument();
  expect(aiResearchRuns).toHaveBeenCalledTimes(1);
  expect(run).toHaveBeenCalledWith("run-restored");
  expect(screen.queryByText("等待第一次分析")).not.toBeInTheDocument();
});

it("lists persisted research, loads another page, and opens an older report", async () => {
  const user = userEvent.setup();
  const aapl = historyItem();
  const msft = historyItem({
    id: "run-history-msft",
    result_id: "ai-22222222222222222222222222222222",
    created_at: "2026-08-10T01:00:00Z",
    updated_at: "2026-08-10T01:15:00Z",
    summary: {
      ticker: "MSFT",
      analysis_date: "2026-08-09",
      depth: 2,
      analysts: ["fundamentals"],
      signal: "Overweight",
    },
  });
  const aiResearchRuns = vi
    .fn()
    .mockResolvedValueOnce({ items: [aapl], next_cursor: "page-2" })
    .mockResolvedValueOnce({ items: [aapl, msft], next_cursor: null });
  const aiResearchResult = vi.fn(async (resultId: string) => (
    resultId === msft.result_id
      ? researchResult({
        result_id: msft.result_id,
        ticker: "MSFT",
        analysis_date: "2026-08-09",
        depth: 2,
        analysts: ["fundamentals"],
        signal: "Overweight",
        final_decision: "Historical MSFT decision",
        complete_report: "# MSFT report",
      })
      : researchResult()
  ));
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns,
    aiResearchResult,
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(within(history).getByText("AAPL")).toBeInTheDocument();
  expect(within(history).getByText("Underweight")).toBeInTheDocument();
  expect(within(history).getByText("深度 1")).toBeInTheDocument();
  await user.click(within(history).getByRole("button", { name: "加载更多" }));
  expect(await within(history).findByText("MSFT")).toBeInTheDocument();
  expect(within(history).getAllByText("AAPL")).toHaveLength(1);
  expect(aiResearchRuns).toHaveBeenNthCalledWith(2, 20, "page-2", expect.any(AbortSignal));
  await user.click(within(history).getByRole("button", { name: "查看 MSFT 报告" }));

  expect(await screen.findByText("Historical MSFT decision")).toBeInTheDocument();
  expect(aiResearchResult).toHaveBeenCalledWith(
    "ai-22222222222222222222222222222222",
    expect.any(AbortSignal),
  );
  expect(
    within(history).getByRole("listitem", { name: /MSFT/ }),
  ).toHaveAttribute("aria-current", "true");
  expect(within(history).queryByRole("button", { name: "加载更多" })).not.toBeInTheDocument();
});

it("keeps loaded history visible and retries the same cursor after pagination fails", async () => {
  const user = userEvent.setup();
  const aapl = historyItem();
  const msft = historyItem({
    id: "run-history-msft",
    result_id: "ai-22222222222222222222222222222222",
    summary: {
      ticker: "MSFT",
      analysis_date: "2026-08-09",
      depth: 1,
      analysts: ["market"],
      signal: "Hold",
    },
  });
  const aiResearchRuns = vi
    .fn()
    .mockResolvedValueOnce({ items: [aapl], next_cursor: "page-2" })
    .mockRejectedValueOnce(new Error("历史加载失败"))
    .mockResolvedValueOnce({ items: [msft], next_cursor: null });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns,
    aiResearchResult: async () => researchResult(),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);
  const history = await screen.findByRole("region", { name: "投研历史" });
  await user.click(within(history).getByRole("button", { name: "加载更多" }));

  expect(await within(history).findByRole("alert")).toHaveTextContent("历史加载失败");
  expect(within(history).getByText("AAPL")).toBeInTheDocument();
  await user.click(within(history).getByRole("button", { name: "重试加载" }));
  expect(await within(history).findByText("MSFT")).toBeInTheDocument();
  expect(aiResearchRuns).toHaveBeenNthCalledWith(3, 20, "page-2", expect.any(AbortSignal));
});

it("keeps an unreadable succeeded task without offering a report action", async () => {
  const unreadable = historyItem({ summary: null });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => ({ items: [unreadable], next_cursor: null }),
    aiResearchResult: async () => { throw new Error("报告无法读取"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(within(history).getByText("报告不可读取")).toBeInTheDocument();
  expect(within(history).queryByRole("button", { name: /查看.*报告/ })).not.toBeInTheDocument();
});

it("distinguishes a failed history item by safe error category and message", async () => {
  const failed = historyItem({
    id: "run-history-failed",
    state: "failed",
    progress: 1,
    result_id: null,
    summary: null,
    error: {
      code: "ai_research_authentication_error",
      message: "模型服务拒绝了认证，请检查 TradingAgents 使用的 API 密钥。",
      details: {},
      retryable: false,
    },
  });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => ({ items: [failed], next_cursor: null }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(within(history).getByText("模型认证失败")).toBeInTheDocument();
  expect(within(history).getByText("模型服务拒绝了认证，请检查 TradingAgents 使用的 API 密钥。")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("shows the requested ticker and an explicit interruption reason for a failed task", async () => {
  const failed = historyItem({
    id: "run-history-interrupted",
    state: "failed",
    progress: 1,
    result_id: null,
    summary: null,
    request: {
      ticker: "AMZN",
      analysis_date: "2026-08-11",
      depth: 2,
      analysts: ["market", "news"],
    },
    error: {
      code: "ai_research_interrupted",
      message: "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
      details: {},
      retryable: true,
    },
  });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => ({ items: [failed], next_cursor: null }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(within(history).getByText("AMZN")).toBeInTheDocument();
  expect(within(history).getByText("任务被中断")).toBeInTheDocument();
  expect(within(history).getByText("2026-08-11")).toBeInTheDocument();
  expect(within(history).getByText("深度 2")).toBeInTheDocument();
  expect(within(history).queryByText("未生成报告")).not.toBeInTheDocument();
});

it("keeps a legacy generic failure in history without presenting it as a current failure", async () => {
  const failed = historyItem({
    id: "run-history-legacy-failed",
    state: "failed",
    progress: 1,
    result_id: null,
    summary: null,
    error: {
      code: "ai_research_failed",
      message: "TradingAgents 分析失败；请在本机检查模型、数据源与网络配置。",
      details: {},
      retryable: false,
    },
  });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => ({ items: [failed], next_cursor: null }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(within(history).getByText("旧版失败 · 原因未记录")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("retries an initial history failure without disabling the research form", async () => {
  const user = userEvent.setup();
  const aiResearchRuns = vi
    .fn()
    .mockRejectedValueOnce(new Error("暂时无法读取历史"))
    .mockResolvedValueOnce({ items: [historyItem()], next_cursor: null });
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns,
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  const history = await screen.findByRole("region", { name: "投研历史" });
  expect(await within(history).findByRole("alert")).toHaveTextContent("暂时无法读取历史");
  expect(screen.getByRole("button", { name: "开始 AI 分析" })).toBeEnabled();
  await user.click(within(history).getByRole("button", { name: "重试历史" }));

  expect(await within(history).findByText("AAPL")).toBeInTheDocument();
  expect(aiResearchRuns).toHaveBeenNthCalledWith(2, 20, undefined, expect.any(AbortSignal));
});

describe("news event symbol handoff", () => {
  it("initializes a trimmed valid mixed-case symbol without starting analysis", async () => {
    const startAiResearch = vi.fn();
    const client = {
      aiResearchStatus: async () => readyStatus,
      aiResearchRuns: async () => emptyHistory,
      startAiResearch,
    } as unknown as ApiClient;
    window.history.replaceState({}, "", "/ai-research?symbol=%20brk.b%20");

    render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

    expect(screen.getByLabelText("股票代码")).toHaveValue("BRK.B");
    expect(startAiResearch).not.toHaveBeenCalled();
    await screen.findByText("TradingAgents 独立环境已就绪");
    expect(startAiResearch).not.toHaveBeenCalled();
  });

  it.each(["bad%2Fsymbol", "ABCDEFGHIJKLMNOPQ", "", "%20%20"])(
    "keeps the safe default for invalid or missing input %s",
    async (symbol) => {
      const startAiResearch = vi.fn();
      const client = {
        aiResearchStatus: async () => readyStatus,
        aiResearchRuns: async () => emptyHistory,
        startAiResearch,
      } as unknown as ApiClient;
      window.history.replaceState({}, "", symbol ? `/ai-research?symbol=${symbol}` : "/ai-research");

      render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

      expect(screen.getByLabelText("股票代码")).toHaveValue("AAPL");
      await screen.findByText("TradingAgents 独立环境已就绪");
      expect(startAiResearch).not.toHaveBeenCalled();
    },
  );
});
