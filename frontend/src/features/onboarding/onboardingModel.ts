import type { DesktopOnboardingState, DesktopOnboardingStep } from "../../api/contracts";

export const onboardingSteps: readonly Exclude<DesktopOnboardingStep, "complete">[] = [
  "profile", "providers", "terms", "bootstrap",
];

export function onboardingStepIndex(step: DesktopOnboardingStep): number {
  return step === "complete" ? onboardingSteps.length : onboardingSteps.indexOf(step);
}

export function mayVisitStep(
  state: DesktopOnboardingState,
  step: DesktopOnboardingStep,
): boolean {
  return onboardingStepIndex(step) <= onboardingStepIndex(state.current_step);
}

export function nextIncompleteStep(state: DesktopOnboardingState): DesktopOnboardingStep {
  return state.current_step;
}
