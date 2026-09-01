import type { DesktopOnboardingState, DesktopOnboardingStep } from "../../api/contracts";

export type OnboardingViewStep = Exclude<DesktopOnboardingStep, "complete">;

export const onboardingSteps: readonly OnboardingViewStep[] = [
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

export function initialOnboardingView(state: DesktopOnboardingState): OnboardingViewStep {
  return state.current_step === "complete" ? "bootstrap" : state.current_step;
}

export function previousOnboardingStep(step: OnboardingViewStep): OnboardingViewStep | null {
  const index = onboardingSteps.indexOf(step);
  return index > 0 ? onboardingSteps[index - 1] ?? null : null;
}

export function nextOnboardingStep(step: OnboardingViewStep): OnboardingViewStep | null {
  const index = onboardingSteps.indexOf(step);
  return index >= 0 && index < onboardingSteps.length - 1
    ? onboardingSteps[index + 1] ?? null
    : null;
}

export function stepIsComplete(
  state: DesktopOnboardingState,
  step: OnboardingViewStep,
): boolean {
  const readiness: Record<OnboardingViewStep, boolean> = {
    profile: state.profile_ready,
    providers: state.providers_ready,
    terms: state.terms_ready,
    bootstrap: state.bootstrap_ready,
  };
  return readiness[step];
}

export function onboardingBlockerCopy(
  state: DesktopOnboardingState,
  step: OnboardingViewStep,
): string {
  if (stepIsComplete(state, step)) return "此步骤已完成";

  if (step === "profile") return "请先保存本机资料";

  if (step === "providers") {
    const count = state.blockers.filter((blocker) =>
      blocker.code === "credential_missing" || blocker.code === "provider_unhealthy"
    ).length;
    return count > 0 ? `还需验证 ${count} 个必需数据源` : "必需数据源尚未全部通过验证";
  }

  if (step === "terms") {
    const count = state.blockers.filter((blocker) =>
      blocker.code === "terms_missing" || blocker.code === "terms_changed"
    ).length;
    return count > 0 ? `还需确认 ${count} 项官方条款` : "官方条款尚未全部确认";
  }

  if (state.blockers.some((blocker) => blocker.code === "rate_limited")) {
    return "数据源限流中，将按计划继续";
  }
  return "真实数据初始化尚未完成";
}

export function nextIncompleteStep(state: DesktopOnboardingState): DesktopOnboardingStep {
  return state.current_step;
}
