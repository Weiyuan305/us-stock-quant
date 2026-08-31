import { describe, expect, it } from "vitest";
import type { DesktopOnboardingState } from "../../api/contracts";
import { mayVisitStep, nextIncompleteStep } from "./onboardingModel";

const state: DesktopOnboardingState = {
  current_step: "terms",
  profile_ready: true,
  providers_ready: true,
  terms_ready: false,
  bootstrap_ready: false,
  blockers: [],
};

describe("onboarding model", () => {
  it("does not let renderer navigation pass the first server blocker", () => {
    expect(mayVisitStep(state, "profile")).toBe(true);
    expect(mayVisitStep(state, "terms")).toBe(true);
    expect(mayVisitStep(state, "bootstrap")).toBe(false);
    expect(nextIncompleteStep(state)).toBe("terms");
  });
});
