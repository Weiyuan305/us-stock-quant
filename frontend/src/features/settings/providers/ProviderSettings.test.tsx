import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { openUrl } from "@tauri-apps/plugin-opener";
import type { ApiClient } from "../../../api/client";
import type { ProviderConfiguration } from "../../../api/contracts";
import { saveProviderSecret } from "../../../desktop/keychain";
import { ProviderSettings } from "./ProviderSettings";

vi.mock("../../../desktop/keychain", () => ({
  saveProviderSecret: vi.fn().mockResolvedValue({ present: true, suffix: "1234", core_restarted: true }),
  deleteProviderSecret: vi.fn().mockResolvedValue({ present: false, suffix: null, core_restarted: true }),
}));

vi.mock("@tauri-apps/plugin-opener", () => ({
  openUrl: vi.fn(),
}));

const provider: ProviderConfiguration = {
  provider_id: "twelve_data",
  display_name: "Twelve Data",
  registration_url: "https://twelvedata.com/register",
  help_url: "https://twelvedata.com/docs",
  capabilities: ["quotes", "bars"],
  credential_fields: [{ field: "api_key", label: "API Key", secret: true, required: true }],
  required: true,
  enabled: true,
  non_secret: {},
  secret_present: { api_key: false },
  secret_suffix: { api_key: null },
  updated_at: null,
};

const modelProvider: ProviderConfiguration = {
  provider_id: "openai_compatible",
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

describe("provider settings", () => {
  beforeEach(() => vi.clearAllMocks());

  it("saves a FFIEC PWS token through local Keychain API on the web without exposing it", async () => {
    Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
    const ffiec: ProviderConfiguration = {
      provider_id: "ffiec_pws",
      display_name: "FFIEC PWS",
      registration_url: "https://cdr.ffiec.gov/public/PWS/PWSPage.aspx",
      help_url: "https://cdr.ffiec.gov/public/Files/SIS611_-_Retrieve_Public_Data_via_Web_Service.pdf",
      capabilities: ["reporting_periods", "submission_times"],
      credential_fields: [
        { field: "username", label: "PWS 用户名", secret: false, required: true },
        { field: "token", label: "REST 安全令牌", secret: true, required: true },
      ],
      required: false,
      enabled: true,
      non_secret: {},
      secret_present: { token: false },
      secret_suffix: { token: null },
      updated_at: null,
    };
    const updated = {
      ...ffiec,
      non_secret: { username: "my-pws-user" },
      secret_present: { token: true },
      secret_suffix: { token: "1234" },
    };
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([ffiec]),
      saveFfiecPwsToken: vi.fn().mockResolvedValue({ present: true, suffix: "1234", core_restarted: false }),
      updateProviderConfiguration: vi.fn().mockResolvedValue(updated),
      testProviderConfiguration: vi.fn().mockResolvedValue({
        provider_id: "ffiec_pws", state: "healthy",
        capabilities: { reporting_periods: "available", submission_times: "available" },
        quota: { credits_used: 2, credits_left: null, resets_at: null },
        checked_at: "2026-10-09T00:00:00Z", error: null,
      }),
    } as unknown as ApiClient;
    render(<ProviderSettings api={api} />);

    expect((await screen.findByText("FFIEC PWS")).closest("article")).toHaveAttribute("id", "ffiec-pws");
    await userEvent.click(await screen.findByRole("button", { name: "配置" }));
    await userEvent.type(screen.getByLabelText("PWS 用户名"), "my-pws-user");
    await userEvent.type(screen.getByLabelText("REST 安全令牌"), "private-token-1234");
    await userEvent.click(screen.getByRole("button", { name: "保存并测试" }));

    await waitFor(() => expect(api.saveFfiecPwsToken).toHaveBeenCalledWith("private-token-1234"));
    expect(saveProviderSecret).not.toHaveBeenCalled();
    expect(api.updateProviderConfiguration).toHaveBeenCalledWith("ffiec_pws", expect.objectContaining({
      non_secret: { username: "my-pws-user" }, secret_suffix: { token: "1234" },
    }));
    expect(await screen.findByText("已保存 · ••••1234")).toBeVisible();
    expect(screen.queryByDisplayValue("private-token-1234")).not.toBeInTheDocument();
    expect(screen.getByText("FFIEC 接口已连通")).toBeVisible();
    expect(screen.getByText(/尚不能直接用于严格点时回测/)).toBeVisible();
  });

  it("saves through Keychain, clears the input, masks the receipt, and runs a real capability test", async () => {
    const updated = { ...provider, secret_present: { api_key: true }, secret_suffix: { api_key: "1234" } };
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([provider]),
      updateProviderConfiguration: vi.fn().mockResolvedValue(updated),
      testProviderConfiguration: vi.fn().mockResolvedValue({
        provider_id: "twelve_data",
        state: "healthy",
        capabilities: { quotes: "available", bars: "available" },
        quota: { credits_used: 2, credits_left: null, resets_at: null },
        checked_at: "2026-08-31T12:00:00Z",
        error: null,
      }),
    } as unknown as ApiClient;
    render(<ProviderSettings api={api} />);

    await userEvent.click(await screen.findByRole("button", { name: "配置" }));
    const input = screen.getByLabelText("API Key");
    await userEvent.type(input, "test-secret-1234");
    await userEvent.click(screen.getByRole("button", { name: "保存并测试" }));

    await waitFor(() => expect(saveProviderSecret).toHaveBeenCalledWith(expect.objectContaining({
      provider_id: "twelve_data", field: "api_key", value: "test-secret-1234",
    })));
    expect(await screen.findByText("已保存 · ••••1234")).toBeVisible();
    expect(screen.queryByDisplayValue("test-secret-1234")).not.toBeInTheDocument();
    expect(screen.getByText("全部能力已验证")).toBeVisible();
  });

  it("does not offer an empty credential editor for public official providers", async () => {
    const publicProvider: ProviderConfiguration = {
      provider_id: "us_treasury",
      display_name: "U.S. Treasury",
      registration_url: "https://fiscaldata.treasury.gov/",
      help_url: "https://fiscaldata.treasury.gov/api-documentation/",
      capabilities: ["risk_free_rate"],
      credential_fields: [],
      required: true,
      enabled: true,
      non_secret: {},
      secret_present: {},
      secret_suffix: {},
      updated_at: null,
    };
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([publicProvider]),
    } as unknown as ApiClient;

    render(<ProviderSettings api={api} />);

    expect(await screen.findByText("无需凭据 · 公开官方来源")).toBeVisible();
    const official = screen.getByRole("link", { name: "查看官方来源 ↗" });
    expect(official).toHaveAttribute("href", "https://fiscaldata.treasury.gov/");
    expect(official).not.toHaveAttribute("target");
    expect(official.getAttribute("rel")).toContain("noopener");
    expect(official.getAttribute("rel")).toContain("noreferrer");
    expect(screen.queryByRole("button", { name: "配置" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "测试连接" })).toBeVisible();
  });

  it("uses a browser-native HTTPS link for credential registration on the web", async () => {
    Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([provider]),
    } as unknown as ApiClient;
    render(<ProviderSettings api={api} />);

    const official = await screen.findByRole("link", { name: "注册 / 获取凭据 ↗" });
    expect(official).toHaveAttribute("href", "https://twelvedata.com/register");
    expect(official).not.toHaveAttribute("target");
  });

  it("reports an official-link opener failure in settings", async () => {
    Object.defineProperty(window, "__TAURI_INTERNALS__", { value: {}, configurable: true });
    vi.mocked(openUrl).mockRejectedValueOnce(new Error("opener unavailable"));
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([provider]),
    } as unknown as ApiClient;
    render(<ProviderSettings api={api} />);

    await userEvent.click(await screen.findByRole("button", { name: "注册 / 获取凭据 ↗" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("未能打开官方页面");
    Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
  });

  it("presents model credentials in a dedicated expanded section instead of burying them in data sources", async () => {
    const api = {
      providerConfigurations: vi.fn().mockResolvedValue([provider, modelProvider]),
    } as unknown as ApiClient;

    render(<ProviderSettings api={api} />);

    expect(await screen.findByRole("heading", { name: "模型服务" })).toBeVisible();
    expect(screen.getByText(/同一套配置供新闻分析与 Agent 投研共用/)).toBeVisible();
    expect(screen.getByLabelText("API Base URL")).toBeVisible();
    expect(screen.getByLabelText("Model")).toBeVisible();
    expect(screen.getByLabelText("API Key")).toBeVisible();
    expect(screen.getAllByText("OpenAI-compatible model")).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "配置" })).toHaveLength(1);
  });

  it("persists model endpoint and model name before saving the Keychain secret that restarts Core", async () => {
    const updated = {
      ...modelProvider,
      enabled: true,
      non_secret: { base_url: "https://api.openai.com/v1", model: "gpt-5-mini" },
      secret_present: { api_key: true },
      secret_suffix: { api_key: "1234" },
    };
    const updateProviderConfiguration = vi.fn().mockResolvedValue(updated);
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
    } as unknown as ApiClient;

    render(<ProviderSettings api={api} />);

    await userEvent.type(await screen.findByLabelText("API Base URL"), "https://api.openai.com/v1");
    await userEvent.type(screen.getByLabelText("Model"), "gpt-5-mini");
    await userEvent.type(screen.getByLabelText("API Key"), "test-model-key-1234");
    await userEvent.click(screen.getByRole("button", { name: "保存并测试" }));

    await waitFor(() => expect(api.updateProviderConfiguration).toHaveBeenCalledTimes(2));
    expect(api.updateProviderConfiguration).toHaveBeenNthCalledWith(1, "openai_compatible", expect.objectContaining({
      enabled: true,
      non_secret: { base_url: "https://api.openai.com/v1", model: "gpt-5-mini" },
      secret_suffix: {},
    }));
    expect(api.updateProviderConfiguration).toHaveBeenNthCalledWith(2, "openai_compatible", expect.objectContaining({
      secret_suffix: { api_key: "1234" },
    }));
    expect(updateProviderConfiguration.mock.invocationCallOrder[0]).toBeLessThan(
      vi.mocked(saveProviderSecret).mock.invocationCallOrder[0],
    );
    expect(screen.getByText("全部能力已验证")).toBeVisible();
  });
});
