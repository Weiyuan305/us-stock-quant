import { useEffect, useState } from "react";
import type { DesktopBackup } from "../../../api/contracts";
import { ApiClient, ApiError } from "../../../api/client";
import { useApi } from "../../../app/ApiProvider";

export function BackupSettings({ api: suppliedApi }: { api?: ApiClient } = {}) {
  const contextApi = useApi();
  const api = suppliedApi ?? contextApi;
  const [items, setItems] = useState<DesktopBackup[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api.desktopBackups(controller.signal).then(setItems, (reason) => {
      if (!controller.signal.aborted) setError(reason instanceof ApiError ? reason.message : "无法读取本机备份。");
    });
    return () => controller.abort();
  }, [api]);
  const create = async () => {
    setBusy(true); setError(null); setMessage(null);
    try {
      const item = await api.createDesktopBackup();
      setItems((current) => [item, ...current.filter((value) => value.backup_id !== item.backup_id)]);
      setMessage("已创建并校验本机备份。");
    } catch (reason) { setError(reason instanceof ApiError ? reason.message : "本机备份创建失败。"); }
    finally { setBusy(false); }
  };
  const diagnostics = async () => {
    setBusy(true); setError(null); setMessage(null);
    try {
      const result = await api.exportDesktopDiagnostics();
      setMessage(`安全诊断已导出：${result.diagnostic_id}`);
    } catch (reason) { setError(reason instanceof ApiError ? reason.message : "安全诊断导出失败。"); }
    finally { setBusy(false); }
  };
  return <section aria-labelledby="backup-settings-title">
    <header className="settings-section-heading"><div><p className="eyebrow">LOCAL DATA</p><h2 id="backup-settings-title">备份与诊断</h2></div><p>升级前自动备份；手动备份会校验数据库与本机研究工件。诊断包不包含数据库、报告、持仓、密钥或模型输入。</p></header>
    {error && <p role="alert" className="settings-error">{error}</p>}
    {message && <p role="status" className="settings-success">{message}</p>}
    <div className="desktop-setting-card">
      <div className="provider-actions">
        <button type="button" disabled={busy} onClick={() => void create()}>创建校验备份</button>
        <button type="button" disabled={busy} onClick={() => void diagnostics()}>导出安全诊断</button>
      </div>
      <ul className="backup-list">
        {items.slice(0, 7).map((item) => <li key={item.backup_id}><span>{new Date(item.created_at).toLocaleString("zh-CN")}</span><strong>{item.verified ? "已校验" : "不可用"}</strong></li>)}
        {!items.length && <li>尚无手动备份</li>}
      </ul>
    </div>
  </section>;
}
