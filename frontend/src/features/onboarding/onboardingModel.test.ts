import { describe, expect, it } from "vitest";
import type { DesktopOnboardingState } from "../../api/contracts";
import {
  initialOnboardingView,
  mayVisitStep,
  nextIncompleteStep,
  nextOnboardingStep,
  onboardingBlockerCopy,
  previousOnboardingStep,
  stepIsComplete,
} from "./onboardingModel";

const state: DesktopOnboardingState = {
  current_step: "terms",
  profile_ready: true,
  providers_ready: true,
  terms_ready: false,
  bootstrap_ready: false,
  blockers: [],
};

describe("onboarding model", () => {
  it("separates the active view from the first incomplete server gate", () => {
    expect(initialOnboardingView({
      ...state,
      current_step: "complete",
      terms_ready: true,
      bootstrap_ready: true,
    })).toBe("bootstrap");
    expect(previousOnboardingStep("terms")).toBe("providers");
    expect(previousOnboardingStep("profile")).toBeNull();
    expect(nextOnboardingStep("providers")).toBe("terms");
    expect(nextOnboardingStep("bootstrap")).toBeNull();
  });

  it("does not let renderer navigation pass the first server blocker", () => {
    expect(mayVisitStep(state, "profile")).toBe(true);
    expect(mayVisitStep(state, "terms")).toBe(true);
    expect(mayVisitStep(state, "bootstrap")).toBe(false);
    expect(nextIncompleteStep(state)).toBe("terms");
  });

  it("maps every step to the authoritative readiness flag", () => {
    expect(stepIsComplete(state, "profile")).toBe(true);
    expect(stepIsComplete(state, "providers")).toBe(true);
    expect(stepIsComplete(state, "terms")).toBe(false);
    expect(stepIsComplete(state, "bootstrap")).toBe(false);
  });

  it("reports only unresolved required provider blockers", () => {
    const providerState: DesktopOnboardingState = {
      ...state,
      current_step: "providers",
      providers_ready: false,
      blockers: [
        { code: "provider_unhealthy", provider_id: "alpaca", requirement_id: null, recovery_action: "test_provider" },
        { code: "provider_unhealthy", provider_id: "twelve_data", requirement_id: null, recovery_action: "test_provider" },
        { code: "rate_limited", provider_id: "optional_model", requirement_id: null, recovery_action: "wait_until_retry" },
      ],
    };

    expect(onboardingBlockerCopy(providerState, "providers")).toBe("还需验证 2 个必需数据源");
  });

  it("summarizes terms and bootstrap readiness without exposing internal codes", () => {
    const termsState: DesktopOnboardingState = {
      ...state,
      blockers: [
        { code: "terms_missing", provider_id: null, requirement_id: "alpaca", recovery_action: "confirm_terms" },
        { code: "terms_changed", provider_id: null, requirement_id: "sec", recovery_action: "confirm_terms" },
      ],
    };
    expect(onboardingBlockerCopy(termsState, "terms")).toBe("还需确认 2 项官方条款");
    expect(onboardingBlockerCopy({
      ...state,
      current_step: "bootstrap",
      terms_ready: true,
      blockers: [
        { code: "rate_limited", provider_id: "twelve_data", requirement_id: null, recovery_action: "wait_until_retry" },
      ],
    }, "bootstrap")).toBe("数据源限流中，将按计划继续");
  });
});
