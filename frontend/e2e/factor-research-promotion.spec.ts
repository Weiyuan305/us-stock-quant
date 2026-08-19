import { expect, test, type Page, type Route } from "@playwright/test";

type Phase = "candidate" | "activation-pending" | "promoted" | "rollback-pending" | "restored";

const checksum = "a".repeat(64);
const baselineId = "strategy-price-baseline-v2";
const candidateId = "strategy-candidate-e2e";
const gateCodes = [
  "positive_holdout_sharpe",
  "sharpe_improvement",
  "net_return_improvement",
  "drawdown_tolerance",
  "walk_forward_majority",
  "cost_30bps_ir",
  "stress_50bps",
  "delay_resilience",
  "breakeven_cost",
  "adv_capacity",
  "portfolio_validity",
  "deflated_sharpe",
] as const;
const scenarioCodes = ["base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session"] as const;

function scenarios() {
  return scenarioCodes.map((code) => ({
    code,
    status: "completed",
    reason_code: null,
    full_checksum: checksum,
    fold_checksums: Array(5).fill(checksum),
    holdout_checksum: checksum,
    formal_full_checksum: checksum,
    formal_fold_checksums: Array(5).fill(checksum),
    formal_holdout_checksum: checksum,
  }));
}

function metrics() {
  return {
    holdout_sharpe: 0.8,
    holdout_sharpe_gain: 0.2,
    holdout_net_return_gain: 0.05,
    drawdown_degradation: 0,
    better_fold_ratio: 0.8,
    cost_30bps_ir: 0.3,
    stress_holdout_return: 0.02,
    delayed_excess_return: 0.01,
    breakeven_cost_multiple: 3,
    maximum_adv_participation: 0.01,
    portfolio_valid: 1,
    deflated_sharpe_probability: 0.98,
  };
}

type CandidateFailure = "gate" | "stale" | null;

function summary(id: string, phase: Phase, candidateFailure: CandidateFailure = null) {
  const candidate = id === candidateId;
  const status = candidate
    ? phase === "candidate" ? "candidate"
      : phase === "activation-pending" ? "pending"
        : phase === "promoted" ? "formal"
          : phase === "rollback-pending" ? "rollback_pending"
            : "retired"
    : phase === "promoted" || phase === "rollback-pending" ? "retired" : "formal";
  return {
    id,
    parent_version_id: candidate ? baselineId : null,
    target_size: candidate ? 15 : 20,
    rebalance_rule: candidate ? "weekly" : "monthly",
    hard_risk_policy_id: "northstar-hard-risk-v1",
    created_by_run_id: candidate ? "agent-run-e2e" : null,
    content_checksum: checksum,
    created_at: "2026-08-19T10:00:00Z",
    status,
    backtest_id: candidate ? "backtest-e2e" : null,
    gates: candidate ? gateCodes.map((code, index) => ({
      code,
      state: candidateFailure === "gate" && index === 0 ? "failed" : "passed",
      actual: candidateFailure === "gate" && index === 0 ? -0.2 : 0.8,
      threshold: 0,
      reason: candidateFailure === "gate" && index === 0
        ? "Final holdout net Sharpe did not pass the fixed boundary."
        : `${code} passed the fixed promotion boundary.`,
    })) : [],
    required_warnings: [],
    activation_eligible: candidate && phase === "candidate" && candidateFailure === null,
    failure: !candidate || candidateFailure === null ? null : {
      code: candidateFailure === "gate" ? "judge_gate_failed" : "stale_evidence",
      retryable: candidateFailure === "stale",
      message: candidateFailure === "gate"
        ? "The strategy has not passed every fixed promotion gate."
        : "The promotion evidence is stale and must be refreshed.",
    },
  };
}

function activation(phase: Phase) {
  if (phase !== "activation-pending" && phase !== "rollback-pending") return null;
  const rollback = phase === "rollback-pending";
  return {
    id: rollback ? "rollback-e2e" : "activation-e2e",
    mode: "live",
    strategy_version_id: rollback ? baselineId : candidateId,
    replaced_strategy_version_id: rollback ? candidateId : baselineId,
    request_event_id: rollback ? "event-rollback-request" : "event-activation-request",
    approved_by: "local-user",
    approved_at: "2026-08-19T10:01:00Z",
    evidence_checksum: checksum,
    effective_snapshot_id: null,
    effective_signal_batch_id: null,
    rollback_of_activation_id: rollback ? "activation-e2e" : null,
    state: "pending",
    warnings: [],
    note: rollback ? "Restore prior formal version" : "Browser acceptance",
    idempotency_key: rollback ? "rollback-browser-e2e" : "activate-browser-e2e",
    safe_error: null,
    created_at: "2026-08-19T10:01:00Z",
    activated_at: null,
  };
}

async function fulfillJson(route: Route, body: object, status = 200) {
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function installPromotionFixture(
  page: Page,
  options?: {
    refreshFails?: boolean;
    candidateFailure?: Exclude<CandidateFailure, null>;
    activationConflict?: boolean;
  },
) {
  const state: {
    phase: Phase;
    refreshFails: boolean;
    candidateFailure: CandidateFailure;
    activationConflict: boolean;
    orderRequests: string[];
  } = {
    phase: "candidate",
    refreshFails: options?.refreshFails ?? false,
    candidateFailure: options?.candidateFailure ?? null,
    activationConflict: options?.activationConflict ?? false,
    orderRequests: [],
  };
  page.on("request", (request) => {
    if (request.method() === "POST" && /orders?|broker/i.test(new URL(request.url()).pathname)) {
      state.orderRequests.push(request.url());
    }
  });
  await page.route("**/api/v1/research/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/research/overview") {
      const candidate = summary(candidateId, state.phase, state.candidateFailure);
      const baseline = summary(baselineId, state.phase);
      const promoted = state.phase === "promoted" || state.phase === "rollback-pending";
      return fulfillJson(route, {
        active_strategy: {
          mode: "live",
          strategy_version_id: promoted ? candidateId : baselineId,
          activation_event_id: promoted ? "event-candidate-activated" : "event-baseline-activated",
          activation_id: promoted ? "activation-e2e" : "activation-baseline-bootstrap",
          rollback_eligible: promoted,
          lock_version: promoted ? 2 : state.phase === "restored" ? 3 : 1,
          updated_at: "2026-08-19T10:02:00Z",
        },
        pending_activation: activation(state.phase),
        factors: [],
        strategies: [candidate, baseline],
      });
    }
    if (path === "/api/v1/research/strategy-versions") {
      return fulfillJson(route, {
        items: [
          summary(candidateId, state.phase, state.candidateFailure),
          summary(baselineId, state.phase),
        ],
        next_cursor: null,
      });
    }
    const activationMatch = path.match(/^\/api\/v1\/research\/strategy-versions\/([^/]+)\/activation-requests$/);
    if (activationMatch && request.method() === "POST") {
      if (state.activationConflict) {
        return fulfillJson(route, {
          error: {
            code: "activation_conflict",
            message: "The formal strategy changed before this request was committed.",
            details: {},
            retryable: false,
          },
        }, 409);
      }
      state.phase = "activation-pending";
      return fulfillJson(route, { run_id: "run-activate-e2e", state: "queued" }, 202);
    }
    const rollbackMatch = path.match(/^\/api\/v1\/research\/strategy-activations\/([^/]+)\/rollback-requests$/);
    if (rollbackMatch && request.method() === "POST") {
      state.phase = "rollback-pending";
      return fulfillJson(route, { run_id: "run-rollback-e2e", state: "queued" }, 202);
    }
    const diffMatch = path.match(/^\/api\/v1\/research\/strategy-versions\/([^/]+)\/diff$/);
    if (diffMatch) {
      return fulfillJson(route, {
        formal_strategy_version_id: baselineId,
        candidate_strategy_version_id: diffMatch[1],
        factor_changes: [],
        target_size: { formal: 20, candidate: 15 },
        rebalance_rule: { formal: "monthly", candidate: "weekly" },
        holdings: { formal: [], candidate: [] },
        cash: { formal: 1, candidate: 1 },
        turnover: { formal: 0, candidate: 0 },
        evidence_checksum: checksum,
      });
    }
    const versionMatch = path.match(/^\/api\/v1\/research\/strategy-versions\/([^/]+)$/);
    if (versionMatch) {
      const id = decodeURIComponent(versionMatch[1]);
      return fulfillJson(route, {
        version: summary(id, state.phase, state.candidateFailure),
        factors: [{
          factor_version_id: "factor-e2e",
          weight: 1,
          direction: 1,
          transform: { operator: "identity" },
          missing_policy: { missing: null },
        }],
        events: [{
          id: `event-${id}`,
          strategy_version_id: id,
          event_type: id === candidateId && state.phase === "candidate" ? "created" : "activated",
          actor_type: "system",
          actor_id: null,
          created_at: "2026-08-19T10:00:00Z",
        }],
        scenarios: id === candidateId ? scenarios() : [],
        metrics: id === candidateId ? metrics() : null,
      });
    }
    return route.continue();
  });
  await page.route("**/api/v1/runs/*", async (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").at(-1) ?? "");
    const kind = id.includes("activate")
      ? "strategy_activation_request"
      : id.includes("rollback") ? "strategy_rollback_request" : "live_refresh";
    const resultId = id.includes("activate")
      ? "activation-e2e"
      : id.includes("rollback") ? "rollback-e2e" : `snapshot-${state.phase}`;
    await fulfillJson(route, {
      id,
      kind,
      state: "succeeded",
      progress: 1,
      result_id: resultId,
      error: null,
      created_at: "2026-08-19T10:00:00Z",
      updated_at: "2026-08-19T10:00:01Z",
    });
  });
  await page.route("**/api/v1/data/refresh", async (route) => {
    if (state.refreshFails) {
      return fulfillJson(route, {
        error: { code: "live_refresh_failed", message: "LIVE refresh failed.", details: {}, retryable: true },
      }, 503);
    }
    if (state.phase === "activation-pending") state.phase = "promoted";
    else if (state.phase === "rollback-pending") state.phase = "restored";
    return fulfillJson(route, { run_id: "run-refresh-e2e", state: "queued" }, 202);
  });
  return state;
}

async function triggerFixtureLiveRefresh(page: Page): Promise<string> {
  const response = await page.evaluate(async () => {
    const result = await fetch("/api/v1/data/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "live" }),
    });
    return { status: result.status, body: await result.json() as unknown };
  });
  expect(response.status).toBe(202);
  const accepted: unknown = response.body;
  expect(accepted).toEqual({ run_id: "run-refresh-e2e", state: "queued" });
  const terminal = await page.evaluate(async () => {
    const result = await fetch("/api/v1/runs/run-refresh-e2e");
    return { status: result.status, body: await result.json() as Record<string, unknown> };
  });
  expect(terminal.status).toBe(200);
  const run = terminal.body;
  expect(run).toMatchObject({
    id: "run-refresh-e2e",
    kind: "live_refresh",
    state: "succeeded",
    progress: 1,
    error: null,
  });
  expect(typeof run.result_id).toBe("string");
  return String(run.result_id);
}

test("@desktop qualified strategy becomes formal only after LIVE refresh and can roll back", async ({ page }) => {
  const state = await installPromotionFixture(page);
  await page.goto("/research?view=versions");

  await page.getByRole("button", { name: "申请启用" }).click();
  await page.getByLabel("审批备注").fill("Browser acceptance");
  await page.getByRole("button", { name: "创建待生效请求" }).click();
  await expect(page.getByText("等待下一次 LIVE 刷新")).toBeVisible();
  expect(state.phase).toBe("activation-pending");

  await triggerFixtureLiveRefresh(page);
  await page.reload();
  await expect(page.getByText("当前正式策略")).toContainText(candidateId);
  await page.getByRole("button", { name: "申请回滚" }).click();
  await page.getByLabel("回滚备注").fill("Restore prior formal version");
  await page.getByRole("button", { name: "创建回滚请求" }).click();
  await expect(page.getByText("等待下一次 LIVE 刷新")).toBeVisible();

  await triggerFixtureLiveRefresh(page);
  await page.reload();
  await expect(page.getByText("当前正式策略")).toContainText(baselineId);
  expect(state.orderRequests).toEqual([]);
});

test("@desktop failed promotion gate cannot create an activation", async ({ page }) => {
  const state = await installPromotionFixture(page, { candidateFailure: "gate" });
  await page.goto("/research?view=versions");
  await page.getByRole("button", { name: /候选.*strategy-candidate-e2e/ }).click();
  await expect(page.getByRole("button", { name: "申请启用" })).toBeDisabled();
  await expect(page.getByText("Final holdout net Sharpe did not pass the fixed boundary.").first()).toBeVisible();
  await expect(page.getByText("当前正式策略")).toContainText(baselineId);
  expect(state.orderRequests).toEqual([]);
});

test("@desktop stale evidence remains visible and cannot activate", async ({ page }) => {
  const state = await installPromotionFixture(page, { candidateFailure: "stale" });
  await page.goto("/research?view=versions");
  await page.getByRole("button", { name: /候选.*strategy-candidate-e2e/ }).click();
  await expect(page.getByRole("button", { name: "申请启用" })).toBeDisabled();
  await expect(page.getByText("The promotion evidence is stale and must be refreshed.")).toBeVisible();
  await expect(page.getByText("当前正式策略")).toContainText(baselineId);
  expect(state.orderRequests).toEqual([]);
});

test("@desktop activation conflict keeps the formal strategy and uses safe copy", async ({ page }) => {
  const state = await installPromotionFixture(page, { activationConflict: true });
  await page.goto("/research?view=versions");
  await page.getByRole("button", { name: "申请启用" }).click();
  await page.getByLabel("审批备注").fill("Conflict acceptance");
  await page.getByRole("button", { name: "创建待生效请求" }).click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText("正式策略已变化");
  await expect(page.getByText("当前正式策略")).toContainText(baselineId);
  await expect(page.locator("body")).not.toContainText("The formal strategy changed");
  expect(state.orderRequests).toEqual([]);
});

test("@desktop failed LIVE refresh preserves the pending request and formal strategy", async ({ page }) => {
  const state = await installPromotionFixture(page, { refreshFails: true });
  await page.goto("/research?view=versions");
  await page.getByRole("button", { name: "申请启用" }).click();
  await page.getByLabel("审批备注").fill("Refresh failure acceptance");
  await page.getByRole("button", { name: "创建待生效请求" }).click();
  await expect(page.getByText("等待下一次 LIVE 刷新")).toBeVisible();
  const response = await page.evaluate(async () => {
    const result = await fetch("/api/v1/data/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "live" }),
    });
    return result.status;
  });
  expect(response).toBe(503);
  await page.reload();
  await expect(page.getByText("当前正式策略")).toContainText(baselineId);
  expect(state.phase).toBe("activation-pending");
  expect(state.orderRequests).toEqual([]);
});

test("@iphone research workbench has four usable domains without horizontal overflow", async ({ page }) => {
  const state = await installPromotionFixture(page);
  await page.goto("/research?view=overview");
  const workbench = page.getByRole("navigation", { name: "研究工作台" });
  for (const name of ["研究总览", "因子库", "回测实验", "策略版本"]) {
    await expect(workbench.getByRole("link", { name })).toBeVisible();
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)).toBe(false);
  expect(await page.locator("body").textContent()).not.toMatch(/DEMO|演示数据|自动下单/);
  expect(state.orderRequests).toEqual([]);
});
