import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { ResearchPage } from "./ResearchPage";

const checksum = "a".repeat(64);

function summary(id: string, status: "formal" | "reference" | "candidate", eligible = false) {
  return {
    id,
    parent_version_id: status === "formal" || status === "reference" ? null : "strategy-formal",
    target_size: 20,
    rebalance_rule: "monthly" as const,
    hard_risk_policy_id: "northstar-hard-risk-v1" as const,
    created_by_run_id: null,
    content_checksum: checksum,
    created_at: "2026-08-19T10:00:00Z",
    status,
    backtest_id: eligible ? "backtest-1" : null,
    gates: [],
    required_warnings: [],
    activation_eligible: eligible,
    failure: null,
  };
}

function clientFixture() {
  const formal = summary("strategy-formal", "formal");
  const candidate = summary("strategy-candidate", "candidate", true);
  return {
    researchOverview: vi.fn(async () => ({
      active_strategy: {
        mode: "live",
        strategy_version_id: formal.id,
        activation_event_id: "event-formal",
        activation_id: "activation-formal",
        rollback_eligible: false,
        lock_version: 2,
        updated_at: "2026-08-19T10:00:00Z",
      },
      pending_activation: null,
      factors: [],
      strategies: [formal, candidate],
    })),
    quantResearchRuns: vi.fn(async () => ({
      items: [{
        id: "agent-run-1",
        mode: "live",
        question: "验证新的质量因子",
        max_rounds: 8,
        include_trading_reports: true,
        state: "succeeded",
        current_node: "complete",
        completed_rounds: 5,
        campaign_id: "campaign-1",
        stop_reason: "fixed gates satisfied",
        context: null,
        error: null,
        report: null,
        formal_factor_version_ids: [],
        formal_evaluation_ids: [],
        formal_strategy_version_id: candidate.id,
        created_at: "2026-08-19T09:00:00Z",
        updated_at: "2026-08-19T09:20:00Z",
      }],
      next_cursor: null,
    })),
    createQuantResearchRun: vi.fn(async () => ({ run_id: "agent-run-2", state: "queued" })),
    factorDiscoveryBatches: vi.fn(async () => ({ items: [], next_cursor: null })),
    factorVersions: vi.fn(async () => ({ items: [], next_cursor: null })),
    strategyVersions: vi.fn(async () => ({ items: [candidate, formal], next_cursor: null })),
    strategyVersion: vi.fn(async () => ({
      version: candidate,
      factors: [{
        factor_version_id: "factor-1",
        weight: 1,
        direction: 1,
        transform: { operator: "identity" },
        missing_policy: { missing: null },
      }],
      events: [],
      scenarios: [],
      metrics: null,
    })),
    strategyVersionDiff: vi.fn(async () => ({
      formal_strategy_version_id: formal.id,
      candidate_strategy_version_id: candidate.id,
      factor_changes: [],
      target_size: { formal: 20, candidate: 20 },
      rebalance_rule: { formal: "monthly", candidate: "monthly" },
      holdings: { formal: [], candidate: [] },
      cash: { formal: 1_000_000, candidate: 1_000_000 },
      turnover: { formal: 0, candidate: 0 },
      evidence_checksum: checksum,
    })),
  } as unknown as ApiClient;
}

function renderResearch(path: string, client = clientFixture()) {
  window.history.replaceState({}, "", path);
  return {
    client,
    ...render(<ApiProvider client={client}><ResearchPage /></ApiProvider>),
  };
}

it.each([
  ["overview", "研究总览", "研究总览"],
  ["batches", "因子发现批次", "因子发现"],
  ["factors", "因子库", "因子库"],
  ["backtests", "回测实验", "回测实验"],
  ["versions", "策略版本", "策略版本"],
] as const)("supports the %s research deep link", async (view, heading, tabLabel) => {
  renderResearch(`/research?view=${view}`);

  expect(await screen.findByRole("heading", { name: heading })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: tabLabel })).toHaveAttribute("aria-current", "page");
  expect(document.body.textContent).not.toMatch(/DEMO|演示数据|通用失败/);
});

it("updates query history and responds to browser navigation", async () => {
  const user = userEvent.setup();
  renderResearch("/research?view=overview");

  await user.click(await screen.findByRole("link", { name: "因子库" }));
  expect(window.location.search).toBe("?view=factors");
  expect(screen.getByRole("heading", { name: "因子库" })).toBeInTheDocument();

  act(() => {
    window.history.pushState({}, "", "/research?view=versions");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(await screen.findByRole("heading", { name: "策略版本" })).toBeInTheDocument();
});

it("orders formal state, Agent runs, eight gate groups, experiments, and activation", async () => {
  renderResearch("/research?view=overview");

  await screen.findAllByText("strategy-formal");
  const content = document.body.textContent ?? "";
  const ordered = ["正式与候选", "Agent Run", "八组晋级门槛", "最近实验", "启用与回滚"];
  ordered.forEach((label) => expect(screen.getByText(label)).toBeInTheDocument());
  for (let index = 1; index < ordered.length; index += 1) {
    expect(content.indexOf(ordered[index - 1])).toBeLessThan(content.indexOf(ordered[index]));
  }
  expect(screen.getAllByTestId("gate-group")).toHaveLength(8);
  expect(screen.getByText("验证新的质量因子")).toBeInTheDocument();
});

it("presents the seeded active strategy as a research reference, not a formal strategy", async () => {
  const client = clientFixture();
  const reference = summary("strategy-price-baseline-v2", "reference");
  vi.mocked(client.researchOverview).mockResolvedValueOnce({
    ...await client.researchOverview(),
    active_strategy: {
      mode: "live",
      strategy_version_id: reference.id,
      activation_event_id: "event-reference",
      activation_id: "activation-reference",
      rollback_eligible: false,
      lock_version: 1,
      updated_at: "2026-08-19T10:00:00Z",
    },
    strategies: [reference],
  });

  renderResearch("/research?view=overview", client);

  expect(await screen.findByText("当前参考基线")).toBeVisible();
  expect(screen.getByText("仅用于研究比较")).toBeVisible();
  expect(screen.queryByText("已用于 LIVE 决策")).not.toBeInTheDocument();
});

it("opens a new Agent research sheet, submits exact controls, and restores focus", async () => {
  const user = userEvent.setup();
  const { client } = renderResearch("/research?view=overview");
  const trigger = await screen.findByRole("button", { name: "新建 Agent 研究" });

  await user.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "新建 Agent 研究" });
  expect(document.body.style.overflow).toBe("hidden");
  const goal = screen.getByLabelText("研究目标");
  await user.clear(goal);
  await user.type(goal, "验证质量与动量组合的样本外稳定性");
  await user.selectOptions(screen.getByLabelText("最大轮数"), "12");
  await user.click(screen.getByRole("checkbox", { name: "纳入已保存的 TradingAgents 报告" }));
  await user.click(screen.getByRole("button", { name: "创建研究任务" }));

  await waitFor(() => expect(client.createQuantResearchRun).toHaveBeenCalledWith({
    question: "验证质量与动量组合的样本外稳定性",
    max_rounds: 12,
    include_trading_reports: false,
  }));
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(document.body.style.overflow).toBe("");
});

it("closes the Agent sheet with Escape", async () => {
  const user = userEvent.setup();
  renderResearch("/research?view=overview");
  const trigger = await screen.findByRole("button", { name: "新建 Agent 研究" });
  await user.click(trigger);
  await user.keyboard("{Escape}");

  expect(screen.queryByRole("dialog", { name: "新建 Agent 研究" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});
