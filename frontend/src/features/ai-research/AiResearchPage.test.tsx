import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApiClient } from "../../api/client";
import { ApiProvider } from "../../app/ApiProvider";
import { AiResearchPage } from "./AiResearchPage";

const readyStatus = {
  source_installed: true,
  environment_ready: true,
  upstream_version: "0.3.1",
  upstream_commit: "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
  message: "TradingAgents 独立环境已就绪",
};

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/ai-research");
});

it("shows the truthful unavailable state and never pretends analysis can run", async () => {
  const client = {
    aiResearchStatus: async () => ({ ...readyStatus, environment_ready: false, message: "独立环境尚未安装" }),
    aiResearchRuns: async () => ({ items: [] }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AiResearchPage /></ApiProvider>);

  expect(await screen.findByText("独立环境尚未安装")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "开始 AI 分析" })).toBeDisabled();
  expect(screen.getByText(/模型与密钥由 TradingAgents 原生环境管理/)).toBeInTheDocument();
});

it("submits one stock then renders the portfolio decision before native reports", async () => {
  const user = userEvent.setup();
  const startAiResearch = vi.fn(async () => ({ run_id: "run-ai-1", state: "queued" as const }));
  const client = {
    aiResearchStatus: async () => readyStatus,
    aiResearchRuns: async () => ({ items: [] }),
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
    }],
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

describe("news event symbol handoff", () => {
  it("initializes a trimmed valid mixed-case symbol without starting analysis", async () => {
    const startAiResearch = vi.fn();
    const client = {
      aiResearchStatus: async () => readyStatus,
      aiResearchRuns: async () => ({ items: [] }),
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
        aiResearchRuns: async () => ({ items: [] }),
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
