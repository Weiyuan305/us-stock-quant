import { useEffect, useState } from "react";
import {
  autostartStatus,
  deleteAllLocalData,
  quitNorthstar,
  refreshNow,
  setAutostart,
  showLogs,
  type AutostartStatus,
} from "../../../desktop/lifecycle";

export interface DesktopLifecycleClient {
  status(): Promise<AutostartStatus>;
  setAutostart(enabled: boolean): Promise<AutostartStatus>;
  refresh(): Promise<void>;
  showLogs(): Promise<void>;
  quit(): Promise<void>;
  deleteLocalData(confirmation: string): Promise<{ directories_removed: number; keychain_items_removed: number }>;
}

const defaultClient: DesktopLifecycleClient = {
  status: autostartStatus,
  setAutostart,
  refresh: refreshNow,
  showLogs,
  quit: quitNorthstar,
  deleteLocalData: deleteAllLocalData,
};

export function DesktopSettings({ desktop = defaultClient }: { desktop?: DesktopLifecycleClient }) {
  const [autostart, setAutostartState] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState("");
  useEffect(() => { desktop.status().then((value) => setAutostartState(value.enabled), () => setError("无法读取登录启动状态。")); }, [desktop]);
  const toggle = async () => {
    if (autostart === null) return;
    const previous = autostart;
    setBusy(true); setError(null); setAutostartState(!previous);
    try { setAutostartState((await desktop.setAutostart(!previous)).enabled); }
    catch { setAutostartState(previous); setError("登录启动设置未保存，已恢复原状态。"); }
    finally { setBusy(false); }
  };
  return <section aria-labelledby="desktop-settings-title">
    <header className="settings-section-heading"><div><p className="eyebrow">MACOS</p><h2 id="desktop-settings-title">桌面与菜单栏</h2></div><p>关闭窗口只隐藏界面；菜单栏中的 Northstar 会继续真实数据任务。只有“完全退出”会停止本机核心。</p></header>
    {error && <p role="alert" className="settings-error">{error}</p>}
    <div className="desktop-setting-card">
      <label><span><strong>登录时启动</strong><small>完成首次引导后可随系统登录启动</small></span><input type="checkbox" checked={autostart ?? false} disabled={autostart === null || busy} onChange={() => void toggle()} /></label>
      <div className="provider-actions">
        <button type="button" disabled={busy} onClick={() => void desktop.refresh()}>立即刷新真实数据</button>
        <button type="button" disabled={busy} onClick={() => void desktop.showLogs()}>打开本机日志</button>
        <button type="button" className="danger-action" disabled={busy} onClick={() => void desktop.quit()}>完全退出 Northstar</button>
      </div>
      <details className="delete-local-data"><summary>删除这台 Mac 上的全部 Northstar 数据</summary><p>该操作会停止本机服务，并删除数据库、报告、备份、日志和 Northstar 钥匙串项目，无法撤销。</p><label>输入 DELETE NORTHSTAR DATA<input value={confirmation} onChange={(event) => setConfirmation(event.target.value)} /></label><button type="button" className="danger-action" disabled={busy || confirmation !== "DELETE NORTHSTAR DATA"} onClick={() => void desktop.deleteLocalData(confirmation).catch(() => setError("本机数据未删除。"))}>永久删除本机数据</button></details>
    </div>
  </section>;
}
