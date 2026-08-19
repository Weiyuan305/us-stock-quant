import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import { ApiError, type ApiClient } from "../../api/client";
import { StrategyActivationSheet } from "./StrategyActivationSheet";
import { StrategyVersions } from "./StrategyVersions";

const checksum = "d".repeat(64);

function version(eligible: boolean) {
  return {
    id: "strategy-candidate-1",
    parent_version_id: "strategy-formal",
    target_size: 15,
    rebalance_rule: "weekly",
    hard_risk_policy_id: "northstar-hard-risk-v1",
    created_by_run_id: "agent-run-1",
    content_checksum: checksum,
    created_at: "2026-08-19T10:00:00Z",
    status: "candidate",
    backtest_id: "backtest-1",
    gates: [{ code: "positive_holdout_sharpe", state: eligible ? "passed" : "failed", actual: eligible ? 0.8 : -0.2, threshold: 0, reason: eligible ? "样本外 Sharpe 为正。" : "20 日 Rank IC 未达到 0.02" }],
    required_warnings: eligible ? ["optional_provider_coverage"] : [],
    activation_eligible: eligible,
    failure: eligible ? null : { code: "judge_gate_failed", retryable: false, message: "The strategy has not passed every fixed promotion gate." },
  };
}

function clientFixture(eligible: boolean) {
  const item = version(eligible);
  const formal = {
    ...version(false),
    id: "strategy-formal",
    parent_version_id: null,
    status: "formal",
    backtest_id: null,
    gates: [],
    failure: null,
  };
  return {
    researchOverview: vi.fn(async () => ({
      active_strategy: {
        mode: "live",
        strategy_version_id: formal.id,
        activation_event_id: "event-formal",
        activation_id: "activation-formal",
        rollback_eligible: false,
        lock_version: 1,
        updated_at: "2026-08-19T10:00:00Z",
      },
      pending_activation: null,
      factors: [],
      strategies: [item, formal],
    })),
    strategyVersions: vi.fn(async () => ({ items: [item, formal], next_cursor: null })),
    strategyVersion: vi.fn(async (id: string) => ({
      version: id === formal.id ? formal : item,
      factors: [{ factor_version_id: "factor-1", weight: 1, direction: 1, transform: { operator: "identity" }, missing_policy: { missing: null } }],
      events: [{ id: "event-created", strategy_version_id: id, event_type: "created", actor_type: "agent", actor_id: "agent-run-1", created_at: "2026-08-19T10:00:00Z" }],
      scenarios: [],
      metrics: null,
    })),
    strategyVersionDiff: vi.fn(async () => ({
      formal_strategy_version_id: "strategy-formal",
      candidate_strategy_version_id: item.id,
      factor_changes: [],
      target_size: { formal: 20, candidate: 15 },
      rebalance_rule: { formal: "monthly", candidate: "weekly" },
      holdings: { formal: [], candidate: [] },
      cash: { formal: 1, candidate: 1 },
      turnover: { formal: 0, candidate: 0 },
      evidence_checksum: checksum,
    })),
    requestStrategyActivation: vi.fn(async () => ({ id: "run-1", kind: "strategy_activation_request", state: "succeeded", progress: 1, result_id: "activation-1", error: null })),
    requestStrategyRollback: vi.fn(async () => ({ id: "run-2", kind: "strategy_rollback_request", state: "succeeded", progress: 1, result_id: "rollback-1", error: null })),
  } as unknown as ApiClient;
}

it("keeps a hard-failed candidate visible but cannot activate it", async () => {
  const user = userEvent.setup();
  const client = clientFixture(false);
  render(<ApiProvider client={client}><StrategyVersions /></ApiProvider>);

  expect(await screen.findByText("strategy-candidate-1")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /候选.*strategy-candidate-1/ }));
  expect(await screen.findByRole("button", { name: "申请启用" })).toBeDisabled();
  expect(screen.getAllByText("20 日 Rank IC 未达到 0.02")).toHaveLength(2);
  expect(screen.getByText("created")).toBeInTheDocument();
});

it("opens an activation sheet, sends acknowledgements, and restores focus", async () => {
  const user = userEvent.setup();
  const client = clientFixture(true);
  render(<ApiProvider client={client}><StrategyVersions /></ApiProvider>);
  const trigger = await screen.findByRole("button", { name: "申请启用" });
  await user.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "确认策略启用请求" });
  expect(document.body.style.overflow).toBe("hidden");
  await user.click(within(dialog).getByRole("checkbox", { name: /可选数据源覆盖/ }));
  await user.type(within(dialog).getByLabelText("审批备注"), "下一次 LIVE 刷新生效");
  await user.click(within(dialog).getByRole("button", { name: "创建待生效请求" }));

  await waitFor(() => expect(client.requestStrategyActivation).toHaveBeenCalledWith(
    "strategy-candidate-1",
    expect.objectContaining({
      warnings: ["optional_provider_coverage"],
      note: "下一次 LIVE 刷新生效",
    }),
  ));
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(document.body.style.overflow).toBe("");
});

it("refreshes version evidence after an activation conflict", async () => {
  const user = userEvent.setup();
  const client = clientFixture(true);
  vi.mocked(client.requestStrategyActivation).mockRejectedValueOnce(
    new ApiError(409, "activation_conflict", "unsafe raw"),
  );
  render(<ApiProvider client={client}><StrategyVersions /></ApiProvider>);
  await user.click(await screen.findByRole("button", { name: "申请启用" }));
  const dialog = screen.getByRole("dialog", { name: "确认策略启用请求" });
  await user.click(within(dialog).getByRole("checkbox", { name: /可选数据源覆盖/ }));
  await user.type(within(dialog).getByLabelText("审批备注"), "已复核");
  await user.click(within(dialog).getByRole("button", { name: "创建待生效请求" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("正式策略已变化");
  await waitFor(() => expect(client.strategyVersions).toHaveBeenCalledTimes(2));
  expect(document.body.textContent).not.toContain("unsafe raw");
});

it("traps focus, closes with Escape, and supports rollback confirmation", async () => {
  const user = userEvent.setup();
  const client = clientFixture(true);
  const close = vi.fn();
  render(
    <ApiProvider client={client}>
      <StrategyActivationSheet
        mode="rollback"
        identity="activation-1"
        title="strategy-formal"
        warnings={[]}
        onClose={close}
        onCompleted={vi.fn()}
      />
    </ApiProvider>,
  );
  const dialog = screen.getByRole("dialog", { name: "确认策略回滚请求" });
  const note = within(dialog).getByLabelText("回滚备注");
  const cancel = within(dialog).getByRole("button", { name: "取消" });
  expect(note).toHaveFocus();
  await user.tab({ shift: true });
  expect(cancel).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(close).toHaveBeenCalled();
});

it("keeps formal detail visible when candidate-only diff is unavailable", async () => {
  const user = userEvent.setup();
  const client = clientFixture(true);
  vi.mocked(client.strategyVersionDiff).mockRejectedValue(
    new ApiError(409, "activation_conflict", "safe"),
  );
  render(<ApiProvider client={client}><StrategyVersions /></ApiProvider>);

  await user.click(await screen.findByRole("button", { name: /正式.*strategy-formal/ }));
  expect(
    await screen.findByRole("heading", { name: "版本证据 · strategy-formal" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/当前正式策略/)).toHaveTextContent("strategy-formal");
});

it("uses persisted active activation authority for rollback", async () => {
  const user = userEvent.setup();
  const client = clientFixture(true);
  vi.mocked(client.researchOverview).mockResolvedValue({
    active_strategy: {
      mode: "live",
      strategy_version_id: "strategy-formal",
      activation_event_id: "event-formal",
      activation_id: "activation-formal",
      rollback_eligible: true,
      lock_version: 2,
      updated_at: "2026-08-19T10:00:00Z",
    },
    pending_activation: null,
    factors: [],
    strategies: [],
  });
  render(<ApiProvider client={client}><StrategyVersions /></ApiProvider>);

  await user.click(await screen.findByRole("button", { name: /正式.*strategy-formal/ }));
  await user.click(await screen.findByRole("button", { name: "申请回滚" }));
  const dialog = screen.getByRole("dialog", { name: "确认策略回滚请求" });
  await user.type(within(dialog).getByLabelText("回滚备注"), "恢复上一正式版本");
  await user.click(within(dialog).getByRole("button", { name: "创建回滚请求" }));

  await waitFor(() => expect(client.requestStrategyRollback).toHaveBeenCalledWith(
    "activation-formal",
    expect.objectContaining({ note: "恢复上一正式版本" }),
  ));
  expect(await screen.findByText(/等待下一次 LIVE 刷新/)).toBeInTheDocument();
});
