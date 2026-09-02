import { type FormEvent, useEffect, useState } from "react";
import { openUrl } from "@tauri-apps/plugin-opener";
import type {
  DataAuthorityRequirement,
  DesktopOnboardingState,
  DesktopTaskSummary,
  ProviderConfiguration,
  ProviderConnectionResult,
} from "../../api/contracts";
import { ApiClient, ApiError } from "../../api/client";
import { saveProviderSecret } from "../../desktop/keychain";
import { setAutostart } from "../../desktop/lifecycle";
import { useApi } from "../../app/ApiProvider";
import { providerErrorCopy } from "../settings/providers/providerCopy";
import {
  initialOnboardingView,
  mayVisitStep,
  nextOnboardingStep,
  onboardingBlockerCopy,
  onboardingSteps,
  previousOnboardingStep,
  stepIsComplete,
  type OnboardingViewStep,
} from "./onboardingModel";

const stepCopy = {
  profile: "本机资料",
  providers: "数据源",
  terms: "官方条款",
  bootstrap: "真实数据初始化",
} as const;

async function openOfficialLink(url: string) {
  const parsed = new URL(url);
  if (parsed.protocol !== "https:") throw new Error("invalid_official_link");
  if ("__TAURI_INTERNALS__" in window) await openUrl(url);
  else window.open(url, "_blank", "noopener,noreferrer");
}

function safeMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "操作未完成，请检查配置后重试。";
}

export function OnboardingPage({
  api: suppliedApi,
  initial,
  onComplete,
}: {
  api?: ApiClient;
  initial: DesktopOnboardingState;
  onComplete: () => void;
}) {
  const contextApi = useApi();
  const api = suppliedApi ?? contextApi;
  const [state, setState] = useState(initial);
  const [activeStep, setActiveStep] = useState<OnboardingViewStep>(() =>
    initialOnboardingView(initial)
  );
  const [providers, setProviders] = useState<ProviderConfiguration[]>([]);
  const [requirements, setRequirements] = useState<DataAuthorityRequirement[]>([]);
  const [tests, setTests] = useState<Record<string, ProviderConnectionResult>>({});
  const [tasks, setTasks] = useState<DesktopTaskSummary | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = async () => {
    const next = await api.desktopOnboarding();
    setState(next);
    setActiveStep((current) => mayVisitStep(next, current) ? current : initialOnboardingView(next));
    return next;
  };

  const openOfficial = async (url: string) => {
    setError(null);
    try {
      await openOfficialLink(url);
    } catch {
      setError("未能打开官方页面，请检查系统默认浏览器后重试。");
    }
  };

  useEffect(() => {
    if (activeStep === "providers") {
      api.providerConfigurations().then(setProviders, (reason) => setError(safeMessage(reason)));
    }
    if (activeStep === "terms") {
      api.dataAuthorityRequirements().then(
        (result) => setRequirements(result.items),
        (reason) => setError(safeMessage(reason)),
      );
    }
    if (activeStep === "bootstrap") {
      api.desktopTasks().then(setTasks, (reason) => setError(safeMessage(reason)));
    }
  }, [activeStep, api]);

  const createProfile = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy("profile");
    setError(null);
    const form = new FormData(event.currentTarget);
    try {
      await api.createAccount({
        name: String(form.get("name") ?? "").trim(),
        portfolio_id: null,
        activate_legacy: false,
      });
      const next = await refresh();
      setActiveStep(initialOnboardingView(next));
    } catch (reason) {
      setError(safeMessage(reason));
    } finally {
      setBusy(null);
    }
  };

  const saveAndTest = async (
    provider: ProviderConfiguration,
    event: FormEvent<HTMLFormElement>,
  ) => {
    event.preventDefault();
    setBusy(provider.provider_id);
    setError(null);
    const element = event.currentTarget;
    const form = new FormData(element);
    const suffixes = { ...provider.secret_suffix };
    const nonSecret = { ...provider.non_secret };
    const pendingSecrets: Array<{ field: string; value: string }> = [];
    try {
      for (const field of provider.credential_fields) {
        const raw = String(form.get(field.field) ?? "").trim();
        if (field.secret && raw) pendingSecrets.push({ field: field.field, value: raw });
        else if (!field.secret && raw) {
          nonSecret[field.field] = raw;
        }
      }
      if (provider.provider_id === "openai_compatible" && pendingSecrets.length > 0) {
        await api.updateProviderConfiguration(provider.provider_id, {
          enabled: true,
          non_secret: nonSecret,
          secret_suffix: Object.fromEntries(
            Object.entries(suffixes).filter(([, suffix]) => suffix !== null),
          ),
        });
      }
      for (const secret of pendingSecrets) {
        const receipt = await saveProviderSecret({
          provider_id: provider.provider_id,
          field: secret.field,
          value: secret.value,
        });
        suffixes[secret.field] = receipt.suffix;
      }
      for (const field of provider.credential_fields.filter((item) => item.secret)) {
        const input = element.elements.namedItem(field.field);
        if (input instanceof HTMLInputElement) input.value = "";
      }
      const updated = await api.updateProviderConfiguration(provider.provider_id, {
        enabled: true,
        non_secret: nonSecret,
        secret_suffix: suffixes,
      });
      const result = await api.testProviderConfiguration(provider.provider_id);
      setProviders((items) => items.map((item) => item.provider_id === updated.provider_id ? updated : item));
      setTests((items) => ({ ...items, [provider.provider_id]: result }));
      await refresh();
    } catch (reason) {
      for (const field of provider.credential_fields.filter((item) => item.secret)) {
        const input = element.elements.namedItem(field.field);
        if (input instanceof HTMLInputElement) input.value = "";
      }
      setError(safeMessage(reason));
    } finally {
      setBusy(null);
    }
  };

  const confirmTerms = async () => {
    setBusy("terms");
    setError(null);
    try {
      const refreshed = await api.refreshDataAuthorityRequirements(
        requirements.map((item) => item.requirement_id),
      );
      const expiresAt = new Date(Date.now() + 365 * 24 * 60 * 60 * 1000).toISOString();
      for (const item of refreshed.items) {
        if (item.document_checksum === null) throw new Error("terms_capture_missing");
        await api.confirmDataAuthority({
          requirement_id: item.requirement_id,
          document_checksum: item.document_checksum,
          expires_at: expiresAt,
          confirmed: true,
        });
      }
      setRequirements(refreshed.items);
      await refresh();
    } catch (reason) {
      setError(safeMessage(reason));
    } finally {
      setBusy(null);
    }
  };

  const providerCard = (provider: ProviderConfiguration) => (
    <article key={provider.provider_id}>
      <div><h3>{provider.display_name}</h3><button className="link-button" type="button" onClick={() => void openOfficial(provider.registration_url)}>{provider.credential_fields.length ? "注册 / 获取凭据" : "查看官方来源"}</button></div>
      {provider.credential_fields.length === 0 && <p className="provider-no-credentials">无需凭据 · 公开官方来源</p>}
      <form onSubmit={(event) => void saveAndTest(provider, event)}>
        {provider.credential_fields.map((field) => (
          <label key={field.field}>{field.label}
            <input
              name={field.field}
              type={field.secret ? "password" : field.field === "base_url" ? "url" : "text"}
              required={field.required && (!field.secret || !provider.secret_present[field.field])}
              autoComplete="off"
              defaultValue={field.secret ? "" : String(provider.non_secret[field.field] ?? "")}
              placeholder={field.secret && provider.secret_suffix[field.field] ? `已保存 · ••••${provider.secret_suffix[field.field]}` : ""}
            />
          </label>
        ))}
        <button disabled={busy !== null}>{provider.credential_fields.length ? "保存并测试" : "测试连接"}</button>
      </form>
      {tests[provider.provider_id] && (
        <div className={`provider-test-${tests[provider.provider_id].state}`}>
          <strong>{tests[provider.provider_id].state === "healthy" ? "全部能力已验证" : "部分能力未通过"}</strong>
          <ul className="capability-list">
            {provider.capabilities.map((capability) => {
              const capabilityState = tests[provider.provider_id].capabilities[capability] ?? "unknown";
              const copy = capabilityState === "available" ? "已通过" : capabilityState === "unavailable" ? "未通过" : "未确认";
              return <li key={capability} data-state={capabilityState}><span aria-hidden="true" />{capability} · {copy}</li>;
            })}
          </ul>
          {providerErrorCopy(tests[provider.provider_id]) && <p role="alert">{providerErrorCopy(tests[provider.provider_id])}</p>}
        </div>
      )}
    </article>
  );

  const previousStep = previousOnboardingStep(activeStep);
  const nextStep = nextOnboardingStep(activeStep);
  const currentStepComplete = stepIsComplete(state, activeStep);
  const nextLabel = activeStep === "bootstrap"
    ? "进入 Northstar"
    : `下一步：${stepCopy[nextStep!]}`;

  const goForward = () => {
    if (!currentStepComplete) return;
    if (nextStep !== null && mayVisitStep(state, nextStep)) {
      setActiveStep(nextStep);
      return;
    }
    if (activeStep === "bootstrap") onComplete();
  };

  return (
    <main className="onboarding-shell">
      <header>
        <span className="brand-mark" aria-hidden="true">N</span>
        <div><p className="eyebrow">NORTHSTAR · 本机初始化</p><h1>先验证真实数据，再进入研究</h1></div>
      </header>
      <ol className="onboarding-steps" aria-label="初始化步骤">
        {onboardingSteps.map((step) => (
          <li key={step}>
            <button
              type="button"
              aria-current={activeStep === step ? "step" : undefined}
              disabled={!mayVisitStep(state, step)}
              onClick={() => setActiveStep(step)}
            >
              {stepCopy[step]}
            </button>
          </li>
        ))}
      </ol>

      {error && <p role="alert" className="onboarding-error">{error}</p>}

      {activeStep === "profile" && (
        <section className="onboarding-card">
          <h2>本机资料</h2><p>创建只保存在这台 Mac 上的账户资料。</p>
          <form onSubmit={createProfile}>
            <label>账户名称<input name="name" required maxLength={100} autoComplete="off" /></label>
            <button disabled={busy !== null}>保存并继续</button>
          </form>
        </section>
      )}

      {activeStep === "providers" && (
        <section className="onboarding-card">
          <h2>数据源</h2><p>每位用户填写自己的凭据；密钥只写入 macOS 钥匙串。</p>
          <div className="onboarding-provider-list">
            {providers.filter((item) => item.required).map(providerCard)}
          </div>
          {providers.find((item) => item.provider_id === "openai_compatible") && <div className="onboarding-model-service">
            <h3>模型服务（可选）</h3>
            <p>新闻分析与 Agent 投研共用这套 OpenAI-compatible 配置；也可以稍后在“本机设置 → 模型服务”填写。</p>
            <div className="onboarding-provider-list">{providerCard(providers.find((item) => item.provider_id === "openai_compatible")!)}</div>
          </div>}
        </section>
      )}

      {activeStep === "terms" && (
        <section className="onboarding-card">
          <h2>官方条款</h2><p>确认仅用于本人私有研究。系统保存条款校验值，不代替你的判断。</p>
          <ul>{requirements.map((item) => <li key={item.requirement_id}><button className="link-button" type="button" onClick={() => void openOfficial(item.terms_url)}>{item.provider} · 查看官方条款</button></li>)}</ul>
          <button disabled={busy !== null || requirements.length !== 7} onClick={() => void confirmTerms()}>我已逐项阅读并确认</button>
        </section>
      )}

      {activeStep === "bootstrap" && (
        <section className="onboarding-card">
          <h2>真实数据初始化</h2>
          <p>核心正在按数据源额度分批获取历史证据。完成数量由服务端记录，不使用虚构百分比。</p>
          {tasks && <div className="onboarding-bootstrap-counts" role="status">
            <strong>{tasks.completed} / {tasks.total}</strong>
            <span>失败 {tasks.failed} · 限流等待 {tasks.rate_limited}</span>
            <small>{tasks.current_symbol ? `当前 ${tasks.current_symbol}` : tasks.next_retry_at ? `下次重试 ${new Date(tasks.next_retry_at).toLocaleString("zh-CN")}` : "等待后台任务"}</small>
          </div>}
          <button disabled={busy !== null} onClick={() => void Promise.all([refresh(), api.desktopTasks().then(setTasks)])}>检查进度</button>
        </section>
      )}

      <nav className="onboarding-navigation" aria-label="初始化导航">
        <button
          type="button"
          disabled={previousStep === null || busy !== null}
          onClick={() => previousStep !== null && setActiveStep(previousStep)}
        >
          上一步
        </button>
        <p role="status">{onboardingBlockerCopy(state, activeStep)}</p>
        <button
          type="button"
          disabled={!currentStepComplete || busy !== null}
          onClick={goForward}
        >
          {nextLabel}
        </button>
      </nav>
    </main>
  );
}

export function DesktopOnboardingGate({ children }: { children: React.ReactNode }) {
  const api = useApi();
  const [state, setState] = useState<DesktopOnboardingState | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api.desktopOnboarding(controller.signal).then(setState, () => setFailed(true));
    return () => controller.abort();
  }, [api]);
  if (failed) return <div role="alert" className="runtime-startup">无法读取本机初始化状态，请重新启动 Northstar。</div>;
  if (state === null) return <div role="status" className="runtime-startup">正在核验本机配置…</div>;
  if (state.current_step === "complete") return <>{children}</>;
  return <OnboardingPage initial={state} onComplete={() => {
    void setAutostart(true).catch(() => undefined);
    setState({ ...state, current_step: "complete" });
  }} />;
}
