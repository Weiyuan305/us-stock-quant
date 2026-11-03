import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { openUrl } from "@tauri-apps/plugin-opener";
import { ApiClient } from "../../api/client";
import type { DesktopOnboardingState } from "../../api/contracts";
import { saveProviderSecret } from "../../desktop/keychain";
import { OnboardingPage } from "./OnboardingPage";

vi.mock("../../desktop/keychain", () => ({
  saveProviderSecret: vi.fn().mockResolvedValue({
    present: true,
    suffix: "1234",
    core_restarted: true,
  }),
}));

vi.mock("@tauri-apps/plugin-opener", () => ({
  openUrl: vi.fn(),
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

const termsState: DesktopOnboardingState = {
  current_step: "terms",
  profile_ready: true,
  providers_ready: true,
  terms_ready: false,
  bootstrap_ready: false,
  blockers: [{
    code: "terms_missing",
    provider_id: null,
    requirement_id: "alpaca_terms",
    recovery_action: "confirm_terms",
  }],
};

const providersBlockedState: DesktopOnboardingState = {
  current_step: "providers",
  profile_ready: true,
  providers_ready: false,
  terms_ready: false,
  bootstrap_ready: false,
  blockers: [
    { code: "provider_unhealthy", provider_id: "alpaca", requirement_id: null, recovery_action: "test_provider" },
    { code: "provider_unhealthy", provider_id: "twelve_data", requirement_id: null, recovery_action: "test_provider" },
    { code: "rate_limited", provider_id: "openai_compatible", requirement_id: null, recovery_action: "wait_until_retry" },
  ],
};

const completeState: DesktopOnboardingState = {
  current_step: "complete",
  profile_ready: true,
  providers_ready: true,
  terms_ready: true,
  bootstrap_ready: true,
  blockers: [],
};

describe("desktop onboarding", () => {
  it("moves backward and forward only through unlocked steps", async () => {
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([]),
      dataAuthorityRequirements: vi.fn().mockResolvedValue({ items: [] }),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={termsState} onComplete={vi.fn()} />);

    await userEvent.click(screen.getByRole("button", { name: "上一步" }));
    expect(screen.getByRole("heading", { name: "数据源" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "下一步：官方条款" }));
    expect(screen.getByRole("heading", { name: "官方条款" })).toBeVisible();
  });

  it("keeps original SEC filings out of the required eight-source consent", async () => {
    const items = Array.from({ length: 8 }, (_, index) => ({
      requirement_id: `source_${index}/dataset`,
      provider: `source_${index}`,
      dataset: "dataset",
      terms_url: "https://example.com/terms",
      permissions: ["historical_backtest"],
      required: true,
      document_checksum: "a".repeat(64),
      captured_at: "2026-10-08T00:00:00Z",
      confirmed_until: null,
    }));
    const optional = {
      ...items[0],
      requirement_id: "sec_edgar/original_filing",
      provider: "sec_edgar",
      dataset: "original_filing",
      required: false,
    };
    const confirmDataAuthority = vi.fn().mockResolvedValue({});
    const api = {
      dataAuthorityRequirements: vi.fn().mockResolvedValue({ items: [...items, optional] }),
      refreshDataAuthorityRequirements: vi.fn().mockResolvedValue({ items: [...items, optional] }),
      confirmDataAuthority,
      desktopOnboarding: vi.fn().mockResolvedValue(termsState),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={termsState} onComplete={vi.fn()} />);

    expect((await screen.findAllByRole("link", { name: /查看官方条款/ }))).toHaveLength(8);
    expect(screen.getByRole("button", { name: "我已逐项阅读并确认" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "我已逐项阅读并确认" }));
    expect(api.refreshDataAuthorityRequirements).toHaveBeenCalledWith(items.map((item) => item.requirement_id));
    expect(confirmDataAuthority).toHaveBeenCalledTimes(8);
    expect(confirmDataAuthority).not.toHaveBeenCalledWith(expect.objectContaining({
      requirement_id: optional.requirement_id,
    }));
  });

  it("keeps next disabled and explains unresolved required providers", async () => {
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([]),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={providersBlockedState} onComplete={vi.fn()} />);

    expect(screen.getByRole("button", { name: "下一步：官方条款" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("还需验证 2 个必需数据源");
  });

  it("enters Northstar only after the explicit final action", async () => {
    const onComplete = vi.fn();
    const api = {
      desktopTasks: vi.fn().mockResolvedValue({
        total: 0,
        completed: 0,
        failed: 0,
        rate_limited: 0,
        current_symbol: null,
        next_retry_at: null,
        active_operation: null,
        paused: false,
        blockers: [],
      }),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={completeState} onComplete={onComplete} />);

    expect(onComplete).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "进入 Northstar" }));
    expect(onComplete).toHaveBeenCalledTimes(1);
  });

  it("makes completed top steps visitable and future steps disabled", () => {
    const api = {
      dataAuthorityRequirements: vi.fn().mockResolvedValue({ items: [] }),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={termsState} onComplete={vi.fn()} />);

    expect(screen.getByRole("button", { name: "本机资料" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "数据源" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "官方条款" })).toHaveAttribute("aria-current", "step");
    expect(screen.getByRole("button", { name: "真实数据初始化" })).toBeDisabled();
  });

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
    const official = screen.getByRole("link", { name: "查看官方来源" });
    expect(official).toHaveAttribute(
      "href",
      "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
    );
    expect(official).not.toHaveAttribute("target");
    expect(official.getAttribute("rel")).toContain("noopener");
    expect(screen.getByRole("button", { name: "测试连接" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "保存并测试" })).not.toBeInTheDocument();
  });

  it("surfaces an official-link failure instead of silently doing nothing", async () => {
    Object.defineProperty(window, "__TAURI_INTERNALS__", { value: {}, configurable: true });
    vi.mocked(openUrl).mockRejectedValueOnce(new Error("opener unavailable"));
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([{
        provider_id: "wikimedia_sp500",
        display_name: "Wikimedia S&P 500",
        registration_url: "https://www.mediawiki.org/wiki/API:Main_page",
        help_url: "https://www.mediawiki.org/wiki/API:Etiquette",
        capabilities: ["index_constituents"],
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

    await userEvent.click(await screen.findByRole("button", { name: "查看官方来源" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("未能打开官方页面");
    Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
  });

  it("shows an optional model service with all editable OpenAI-compatible fields", async () => {
    const modelProvider = {
      provider_id: "openai_compatible" as const,
      display_name: "OpenAI-compatible model",
      registration_url: "https://platform.openai.com/signup",
      help_url: "https://platform.openai.com/docs/api-reference",
      capabilities: ["news_analysis", "agent_research"],
      credential_fields: [
        { field: "base_url", label: "API Base URL", secret: false, required: true },
        { field: "model", label: "Model", secret: false, required: true },
        { field: "api_key", label: "API Key", secret: true, required: true },
      ],
      required: false,
      enabled: false,
      non_secret: {},
      secret_present: { api_key: false },
      secret_suffix: { api_key: null },
      updated_at: null,
    };
    const updateProviderConfiguration = vi.fn().mockResolvedValue({
      ...modelProvider,
      enabled: true,
      non_secret: { base_url: "https://api.openai.com/v1", model: "gpt-5-mini" },
      secret_present: { api_key: true },
      secret_suffix: { api_key: "1234" },
    });
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([modelProvider]),
      updateProviderConfiguration,
      testProviderConfiguration: vi.fn().mockResolvedValue({
        provider_id: "openai_compatible",
        state: "healthy",
        capabilities: { news_analysis: "available", agent_research: "available" },
        quota: { credits_used: 1, credits_left: null, resets_at: null },
        checked_at: "2026-09-01T12:00:00Z",
        error: null,
      }),
      desktopOnboarding: vi.fn().mockResolvedValue({
        ...profileState,
        current_step: "providers",
        profile_ready: true,
        blockers: [],
      }),
    } as unknown as ApiClient;

    render(<OnboardingPage api={api} initial={{
      ...profileState,
      current_step: "providers",
      profile_ready: true,
      blockers: [],
    }} onComplete={vi.fn()} />);

    expect(await screen.findByRole("heading", { name: "模型服务（可选）" })).toBeVisible();
    expect(screen.getByLabelText("API Base URL")).toBeVisible();
    expect(screen.getByLabelText("Model")).toBeVisible();
    expect(screen.getByLabelText("API Key")).toBeVisible();
    expect(screen.getByText(/新闻分析与 Agent 投研共用/)).toBeVisible();

    await userEvent.type(screen.getByLabelText("API Base URL"), "https://api.openai.com/v1");
    await userEvent.type(screen.getByLabelText("Model"), "gpt-5-mini");
    await userEvent.type(screen.getByLabelText("API Key"), "test-model-key-1234");
    await userEvent.click(screen.getByRole("button", { name: "保存并测试" }));

    expect(await screen.findByText("全部能力已验证")).toBeVisible();
    expect(updateProviderConfiguration).toHaveBeenCalledTimes(2);
    expect(updateProviderConfiguration).toHaveBeenNthCalledWith(1, "openai_compatible", expect.objectContaining({
      non_secret: { base_url: "https://api.openai.com/v1", model: "gpt-5-mini" },
      secret_suffix: {},
    }));
    expect(updateProviderConfiguration.mock.invocationCallOrder[0]).toBeLessThan(
      vi.mocked(saveProviderSecret).mock.invocationCallOrder[0],
    );
  });

  it("shows the exact failed capability and safe recovery message", async () => {
    const secProvider = {
      provider_id: "sec" as const,
      display_name: "SEC EDGAR",
      registration_url: "https://www.sec.gov/edgar/sec-api-documentation",
      help_url: "https://www.sec.gov/os/accessing-edgar-data",
      capabilities: ["filings", "fundamentals"],
      credential_fields: [
        { field: "user_agent", label: "Contact User-Agent", secret: true, required: true },
      ],
      required: true,
      enabled: true,
      non_secret: {},
      secret_present: { user_agent: false },
      secret_suffix: { user_agent: null },
      updated_at: null,
    };
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([secProvider]),
      updateProviderConfiguration: vi.fn().mockResolvedValue({
        ...secProvider,
        secret_present: { user_agent: true },
        secret_suffix: { user_agent: ".com" },
      }),
      testProviderConfiguration: vi.fn().mockResolvedValue({
        provider_id: "sec",
        state: "degraded",
        capabilities: { filings: "available", fundamentals: "unavailable" },
        quota: { credits_used: 2, credits_left: null, resets_at: null },
        checked_at: "2026-09-01T12:00:00Z",
        error: { code: "network_unavailable", retryable: true, retry_at: null },
      }),
      desktopOnboarding: vi.fn().mockResolvedValue(providersBlockedState),
    } as unknown as ApiClient;
    render(<OnboardingPage api={api} initial={providersBlockedState} onComplete={vi.fn()} />);

    await userEvent.type(await screen.findByLabelText("Contact User-Agent"), "Northstar contact@example.com");
    await userEvent.click(screen.getByRole("button", { name: "保存并测试" }));

    expect(await screen.findByText("filings · 已通过")).toBeVisible();
    expect(screen.getByText("fundamentals · 未通过")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("当前网络无法连接官方来源");
  });
});
