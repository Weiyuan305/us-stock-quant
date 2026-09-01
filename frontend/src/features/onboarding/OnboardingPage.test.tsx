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

  it("shows exact server-owned bootstrap counts without a fabricated percentage", async () => {
    const api = {
      desktopTasks: vi.fn().mockResolvedValue({
        total: 63,
        completed: 18,
        failed: 1,
        rate_limited: 44,
        current_symbol: null,
        next_retry_at: "2026-09-01T00:00:00Z",
        active_operation: null,
        paused: false,
        blockers: [],
      }),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={{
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
    expect(await screen.findByText("18 / 63")).toBeVisible();
    expect(screen.getByText("失败 1 · 限流等待 44")).toBeVisible();
    expect(screen.queryByText(/10%/)).not.toBeInTheDocument();
  });

  it("labels public official providers as credential-free and offers a connection test", async () => {
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([{
        provider_id: "nasdaq_trader",
        display_name: "Nasdaq Trader",
        registration_url: "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
        help_url: "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
        capabilities: ["symbol_master"],
        credential_fields: [],
        required: true,
        enabled: true,
        non_secret: {},
        secret_present: {},
        secret_suffix: {},
        updated_at: null,
      }]),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={{
      ...profileState,
      current_step: "providers",
      profile_ready: true,
      blockers: [],
    }} onComplete={vi.fn()} />);

    expect(await screen.findByText("无需凭据 · 公开官方来源")).toBeVisible();
    expect(screen.getByRole("button", { name: "查看官方来源" })).toBeVisible();
    expect(screen.getByRole("button", { name: "测试连接" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "保存并测试" })).not.toBeInTheDocument();
  });
});
