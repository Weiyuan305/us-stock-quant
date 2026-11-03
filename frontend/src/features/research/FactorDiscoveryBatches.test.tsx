import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import { ApiError, type ApiClient } from "../../api/client";
import { FactorDiscoveryBatches } from "./FactorDiscoveryBatches";

const checksum = "a".repeat(64);

function batch() {
  const states = [
    "qualified", "rejected", "blocked", "failed", "qualified",
    "qualified", "qualified", "rejected", "blocked", "qualified",
  ] as const;
  return {
    id: checksum,
    template_id: "northstar-public-evidence-ten-v1",
    template_checksum: checksum,
    context_snapshot_id: "context-1",
    state: "partial" as const,
    counts: { qualified: 5, rejected: 2, blocked: 2, failed: 1 },
    candidates: states.map((state, index) => ({
      id: `${index + 1}`.repeat(64).slice(0, 64),
      sequence: index + 1,
      name: `候选因子 ${index + 1}`,
      family: index < 3 ? "momentum" : "quality",
      factor_version_id: `factor-${index + 1}`,
      trial_attempt_id: `attempt-${index + 1}`,
      recipe_checksum: checksum,
      state,
      development_evaluation_id: `development-${index + 1}`,
      evaluation_id: state === "failed" ? null : `evaluation-${index + 1}`,
      safe_failure_code: state === "failed" ? "factor_execution_failed" : null,
      checksum,
    })),
    blend: null,
    challenger_strategy_version_id: null,
    strategy_lifecycle_state: null,
    backtest_id: null,
    strategy_failure_code: null,
    checksum,
    created_at: "2026-09-03T10:00:00Z",
  };
}

it("shows all ten immutable outcomes without treating blocked or failed as passed", async () => {
  const item = batch();
  const client = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [item], next_cursor: null })),
    factorDiscoveryBatch: vi.fn(async () => item),
    createFactorDiscoveryBatch: vi.fn(),
    resumeFactorDiscoveryBatch: vi.fn(async () => item),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><FactorDiscoveryBatches /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: "因子发现批次" })).toBeVisible();
  expect(screen.getAllByTestId("discovery-candidate")).toHaveLength(10);
  expect(screen.getByText("通过 5")).toBeVisible();
  expect(screen.getByText("拒绝 2")).toBeVisible();
  expect(screen.getByText("阻断 2")).toBeVisible();
  expect(screen.getByText("执行失败 1")).toBeVisible();
  expect(screen.getAllByText("数据阻断")).toHaveLength(2);
  expect(screen.getByText("执行失败")).toBeVisible();
  expect(screen.queryByText("全部有效")).not.toBeInTheDocument();
});

it("keeps polling while a created challenger has no terminal lifecycle result", async () => {
  vi.useFakeTimers();
  const base = batch();
  const postProcessing = {
    ...base,
    state: "completed" as const,
    counts: { qualified: 10, rejected: 0, blocked: 0, failed: 0 },
    candidates: base.candidates.map((candidate) => ({
      ...candidate,
      state: "qualified" as const,
      evaluation_id: `evaluation-${candidate.sequence}`,
      safe_failure_code: null,
    })),
    blend: {
      state: "created",
      included_factor_ids: ["factor-1", "factor-2", "factor-3"],
      weights: { "factor-1": 1 / 3, "factor-2": 1 / 3, "factor-3": 1 / 3 },
      excluded: {},
      correlation_evidence_checksum: checksum,
      source_evaluation_ids: ["evaluation-1", "evaluation-2", "evaluation-3"],
      source_evaluations: {
        "factor-1": "evaluation-1",
        "factor-2": "evaluation-2",
        "factor-3": "evaluation-3",
      },
      development_sessions_checksum: checksum,
      safe_failure_code: null,
      checksum,
    },
    challenger_strategy_version_id: "strategy-discovery-1",
    strategy_lifecycle_state: null,
  };
  const terminal = {
    ...postProcessing,
    strategy_lifecycle_state: "strategy_candidate",
    backtest_id: "backtest-discovery-1",
  };
  const client = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [postProcessing], next_cursor: null })),
    factorDiscoveryBatch: vi.fn(async () => terminal),
  } as unknown as ApiClient;

  try {
    render(<ApiProvider client={client}><FactorDiscoveryBatches /></ApiProvider>);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText("运行中")).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });

    expect(client.factorDiscoveryBatch).toHaveBeenCalledWith(postProcessing.id, expect.any(AbortSignal));
    expect(screen.getByText("已完成")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("creates the fixed batch and only offers resume for execution failures", async () => {
  const user = userEvent.setup();
  const emptyClient = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [], next_cursor: null })),
    createFactorDiscoveryBatch: vi.fn(async () => batch()),
  } as unknown as ApiClient;
  const view = render(<ApiProvider client={emptyClient}><FactorDiscoveryBatches /></ApiProvider>);

  await user.click(await screen.findByRole("button", { name: "运行固定十因子批次" }));
  expect(emptyClient.createFactorDiscoveryBatch).toHaveBeenCalledWith(
    "northstar-public-evidence-ten-v1",
    expect.stringMatching(/^factor-discovery-/),
  );

  view.unmount();
  const partial = batch();
  const client = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [partial], next_cursor: null })),
    factorDiscoveryBatch: vi.fn(async () => partial),
    resumeFactorDiscoveryBatch: vi.fn(async () => partial),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><FactorDiscoveryBatches /></ApiProvider>);
  await user.click(await screen.findByRole("button", { name: "重试执行失败项" }));
  expect(client.resumeFactorDiscoveryBatch).toHaveBeenCalledWith(partial.id);
  expect(screen.queryByRole("button", { name: /重试拒绝/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /重试阻断/ })).not.toBeInTheDocument();
});

it("prevents another resume while the batch is already running", async () => {
  const user = userEvent.setup();
  const item = { ...batch(), state: "running" as const };
  const client = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [item], next_cursor: null })),
    factorDiscoveryBatch: vi.fn(async () => item),
    resumeFactorDiscoveryBatch: vi.fn(),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><FactorDiscoveryBatches /></ApiProvider>);
  const button = await screen.findByRole("button", { name: "重试执行失败项" });
  expect(button).toBeDisabled();
  await user.click(button);
  expect(client.resumeFactorDiscoveryBatch).not.toHaveBeenCalled();
});

it("explains when the complete LIVE point-in-time history is not ready", async () => {
  const user = userEvent.setup();
  const client = {
    factorDiscoveryBatches: vi.fn(async () => ({ items: [], next_cursor: null })),
    createFactorDiscoveryBatch: vi.fn(async () => {
      throw new ApiError(
        503,
        "factor_discovery_data_not_ready",
        "A complete LIVE point-in-time history is required before factor discovery can run.",
      );
    }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><FactorDiscoveryBatches /></ApiProvider>);
  await user.click(await screen.findByRole("button", { name: "运行固定十因子批次" }));

  expect(screen.getByRole("alert")).toHaveTextContent(
    "真实点时历史尚未完整，固定 Judge 不会使用缺失数据或演示数据代替。",
  );
});
