import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiClient } from "../../api/client";
import type { DesktopOnboardingState } from "../../api/contracts";
import { OnboardingPage } from "./OnboardingPage";

vi.mock("../../desktop/keychain", () => ({
  saveProviderSecret: vi.fn().mockResolvedValue({
    present: true,
    suffix: "1234",
    core_restarted: true,
  }),
}));

const profileState: DesktopOnboardingState = {
  current_step: "profile",
  profile_ready: false,
  providers_ready: false,
  terms_ready: false,
  bootstrap_ready: false,
  blockers: [{
    code: "profile_missing",
    provider_id: null,
    requirement_id: null,
    recovery_action: "complete_profile",
  }],
};

describe("desktop onboarding", () => {
  it("cannot advance when the server still reports the profile blocker", async () => {
    const api = {
      createAccount: vi.fn().mockResolvedValue({}),
      desktopOnboarding: vi.fn().mockResolvedValue(profileState),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={profileState} onComplete={vi.fn()} />);

    await userEvent.type(screen.getByLabelText("账户名称"), "我的研究账户");
    await userEvent.click(screen.getByRole("button", { name: "保存并继续" }));

    expect(await screen.findByRole("heading", { name: "本机资料" })).toBeVisible();
    expect(api.desktopOnboarding).toHaveBeenCalledTimes(1);
  });

  it("shows only count-driven bootstrap copy", () => {
    render(<OnboardingPage api={{} as ApiClient} initial={{
      ...profileState,
      current_step: "bootstrap",
      profile_ready: true,
      providers_ready: true,
      terms_ready: true,
      blockers: [{
        code: "bootstrap_in_progress",
        provider_id: null,
        requirement_id: null,
        recovery_action: "retry_task",
      }],
    }} onComplete={vi.fn()} />);

    expect(screen.getByText(/不使用虚构百分比/)).toBeVisible();
    expect(screen.queryByText(/10%/)).not.toBeInTheDocument();
  });
});
