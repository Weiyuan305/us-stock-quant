import { type FormEvent, useState } from "react";
import { openUrl } from "@tauri-apps/plugin-opener";
import type { ProviderConfiguration, ProviderConnectionResult } from "../../../api/contracts";
import { providerErrorCopy, providerPurpose } from "./providerCopy";

export function ProviderCard({
  provider,
  result,
  busy,
  onSave,
  onDelete,
  onTest,
  expanded = false,
}: {
  provider: ProviderConfiguration;
  result: ProviderConnectionResult | null;
  busy: boolean;
  onSave: (form: HTMLFormElement) => Promise<void>;
  onDelete: (field: string) => Promise<void>;
  onTest: () => Promise<void>;
  expanded?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [officialError, setOfficialError] = useState<string | null>(null);
  const hasCredentials = provider.credential_fields.length > 0;
  const showEditor = expanded || editing;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void onSave(event.currentTarget).then(() => {
      if (!expanded) setEditing(false);
    });
  };
  const official = async (url: string) => {
    setOfficialError(null);
    try {
      const parsed = new URL(url);
      if (parsed.protocol !== "https:") throw new Error("invalid_official_link");
      if ("__TAURI_INTERNALS__" in window) await openUrl(url);
      else window.open(url, "_blank", "noopener,noreferrer");
    } catch {
      setOfficialError("未能打开官方页面，请检查系统默认浏览器后重试。");
    }
  };
  return (
    <article className={`settings-provider-card ${provider.required ? "required" : "optional"}`}>
      <header>
        <div><h3>{provider.display_name}</h3><p>{providerPurpose[provider.provider_id]}</p></div>
        <span>{provider.required ? "必需" : "可选"}</span>
      </header>
      <div className="provider-actions">
        <button type="button" className="text-action" onClick={() => void official(provider.registration_url)}>{hasCredentials ? "注册 / 获取凭据 ↗" : "查看官方来源 ↗"}</button>
        <button type="button" className="text-action" onClick={() => void official(provider.help_url)}>官方文档 ↗</button>
      </div>
      {officialError && <p role="alert" className="provider-link-error">{officialError}</p>}
      {!hasCredentials && <p className="provider-no-credentials">无需凭据 · 公开官方来源</p>}
      <ul className="capability-list">
        {provider.capabilities.map((capability) => (
          <li key={capability} data-state={result?.capabilities[capability] ?? "unknown"}>
            <span aria-hidden="true" />{capability} · {result?.capabilities[capability] ?? "尚未测试"}
          </li>
        ))}
      </ul>
      <div className="saved-secret-list">
        {provider.credential_fields.filter((field) => field.secret).map((field) => (
          <p key={field.field}>
            <span>{field.label}</span>
            <strong>{provider.secret_suffix[field.field] ? `已保存 · ••••${provider.secret_suffix[field.field]}` : "未配置"}</strong>
            {provider.secret_present[field.field] && <button type="button" disabled={busy} onClick={() => void onDelete(field.field)}>删除</button>}
          </p>
        ))}
      </div>
      {showEditor && (
        <form onSubmit={submit}>
          {provider.credential_fields.map((field) => (
            <label key={field.field}>{field.label}
              <input
                name={field.field}
                type={field.secret ? "password" : field.field === "base_url" ? "url" : "text"}
                autoComplete="off"
                required={field.required && (!field.secret || !provider.secret_present[field.field])}
                defaultValue={field.secret ? "" : String(provider.non_secret[field.field] ?? "")}
              />
            </label>
          ))}
          <div><button disabled={busy}>保存并测试</button>{!expanded && <button type="button" disabled={busy} onClick={() => setEditing(false)}>取消</button>}</div>
        </form>
      )}
      {!showEditor && <div className="provider-actions">{hasCredentials && <button type="button" disabled={busy} onClick={() => setEditing(true)}>配置</button>}<button type="button" disabled={busy} onClick={() => void onTest()}>测试连接</button></div>}
      {result && <div className={`provider-test-result ${result.state}`}>
        <strong>{result.state === "healthy" ? "全部能力已验证" : result.state === "degraded" ? "部分能力可用" : "连接未通过"}</strong>
        {result.quota && <small>本次探测请求 {result.quota.credits_used} 次</small>}
        {providerErrorCopy(result) && <p role="alert">{providerErrorCopy(result)}</p>}
      </div>}
    </article>
  );
}
