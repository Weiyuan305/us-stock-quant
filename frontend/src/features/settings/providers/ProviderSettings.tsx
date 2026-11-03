import { useEffect, useState } from "react";
import type { ProviderConfiguration, ProviderConnectionResult, ProviderId } from "../../../api/contracts";
import { ApiClient, ApiError } from "../../../api/client";
import { deleteProviderSecret, saveProviderSecret } from "../../../desktop/keychain";
import { useApi } from "../../../app/ApiProvider";
import { ProviderCard } from "./ProviderCard";

function safeError(error: unknown) {
  return error instanceof ApiError ? error.message : "操作未完成，请检查配置后重试。";
}

export function ProviderSettings({ api: suppliedApi }: { api?: ApiClient } = {}) {
  const contextApi = useApi();
  const api = suppliedApi ?? contextApi;
  const [providers, setProviders] = useState<ProviderConfiguration[]>([]);
  const [tests, setTests] = useState<Partial<Record<ProviderId, ProviderConnectionResult>>>({});
  const [busy, setBusy] = useState<ProviderId | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => api.providerConfigurations().then(setProviders, (reason) => setError(safeError(reason)));
  useEffect(() => { void load(); }, [api]);
  useEffect(() => {
    if (window.location.hash === "#ffiec-pws" && providers.some((item) => item.provider_id === "ffiec_pws")) {
      document.getElementById("ffiec-pws")?.scrollIntoView?.({ block: "start" });
    }
  }, [providers]);

  const test = async (providerId: ProviderId) => {
    setBusy(providerId); setError(null);
    try {
      const result = await api.testProviderConfiguration(providerId);
      setTests((values) => ({ ...values, [providerId]: result }));
      await load();
    } catch (reason) { setError(safeError(reason)); }
    finally { setBusy(null); }
  };

  const save = async (provider: ProviderConfiguration, form: HTMLFormElement) => {
    setBusy(provider.provider_id); setError(null);
    const data = new FormData(form);
    const suffixes = { ...provider.secret_suffix };
    const nonSecret = { ...provider.non_secret };
    const pendingSecrets: Array<{ field: string; value: string }> = [];
    try {
      for (const field of provider.credential_fields) {
        const value = String(data.get(field.field) ?? "").trim();
        if (field.secret && value) pendingSecrets.push({ field: field.field, value });
        else if (!field.secret && value) nonSecret[field.field] = value;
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
        const receipt = provider.provider_id === "ffiec_pws" && !("__TAURI_INTERNALS__" in window)
          ? await api.saveFfiecPwsToken(secret.value)
          : await saveProviderSecret({
            provider_id: provider.provider_id,
            field: secret.field,
            value: secret.value,
          });
        suffixes[secret.field] = receipt.suffix;
      }
      for (const field of provider.credential_fields.filter((item) => item.secret)) {
        const input = form.elements.namedItem(field.field);
        if (input instanceof HTMLInputElement) input.value = "";
      }
      const updated = await api.updateProviderConfiguration(provider.provider_id, {
        enabled: true, non_secret: nonSecret, secret_suffix: suffixes,
      });
      setProviders((items) => items.map((item) => item.provider_id === updated.provider_id ? updated : item));
      const result = await api.testProviderConfiguration(provider.provider_id);
      setTests((values) => ({ ...values, [provider.provider_id]: result }));
    } catch (reason) {
      for (const field of provider.credential_fields.filter((item) => item.secret)) {
        const input = form.elements.namedItem(field.field);
        if (input instanceof HTMLInputElement) input.value = "";
      }
      setError(safeError(reason));
    }
    finally { setBusy(null); }
  };

  const remove = async (provider: ProviderConfiguration, field: string) => {
    setBusy(provider.provider_id); setError(null);
    try {
      if (provider.provider_id === "ffiec_pws" && !("__TAURI_INTERNALS__" in window)) {
        await api.deleteFfiecPwsToken();
      } else {
        await deleteProviderSecret({ provider_id: provider.provider_id, field });
      }
      const suffixes = { ...provider.secret_suffix, [field]: null };
      const updated = await api.updateProviderConfiguration(provider.provider_id, {
        enabled: provider.enabled, non_secret: provider.non_secret, secret_suffix: suffixes,
      });
      setProviders((items) => items.map((item) => item.provider_id === updated.provider_id ? updated : item));
      setTests((items) => ({ ...items, [provider.provider_id]: undefined }));
    } catch (reason) { setError(safeError(reason)); }
    finally { setBusy(null); }
  };

  const modelProvider = providers.find((provider) => provider.provider_id === "openai_compatible");
  const dataProviders = providers.filter((provider) => provider.provider_id !== "openai_compatible");
  const card = (provider: ProviderConfiguration, expanded = false) => <ProviderCard
        key={provider.provider_id}
        provider={provider}
        result={tests[provider.provider_id] ?? null}
        busy={busy === provider.provider_id}
        onSave={(form) => save(provider, form)}
        onDelete={(field) => remove(provider, field)}
        onTest={() => test(provider.provider_id)}
        expanded={expanded}
      />;

  return <>
    {error && <p role="alert" className="settings-error">{error}</p>}
    {modelProvider && <section aria-labelledby="model-settings-title">
      <header className="settings-section-heading"><div><p className="eyebrow">AI MODEL</p><h2 id="model-settings-title">模型服务</h2></div><p>同一套配置供新闻分析与 Agent 投研共用。API Key 保存在 macOS 钥匙串，Base URL 与模型名保存在本机 SQLite。</p></header>
      {card(modelProvider, true)}
    </section>}
    <section aria-labelledby="provider-settings-title">
      <header className="settings-section-heading"><div><p className="eyebrow">REAL DATA</p><h2 id="provider-settings-title">数据源</h2></div><p>密钥保存在 macOS 钥匙串，Northstar 只显示末四位与真实能力探测结果。</p></header>
      <div className="settings-provider-grid">{dataProviders.map((provider) => card(provider))}</div>
    </section>
  </>;
}
