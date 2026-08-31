import { useEffect, useState } from "react";
import {
  autostartStatus,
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
}

const defaultClient: DesktopLifecycleClient = {
  status: autostartStatus,
  setAutostart,
  refresh: refreshNow,
  showLogs,
  quit: quitNorthstar,
};

export function DesktopSettings({ desktop = defaultClient }: { desktop?: DesktopLifecycleClient }) {
  const [autostart, setAutostartState] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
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
    </div>
  </section>;
}
