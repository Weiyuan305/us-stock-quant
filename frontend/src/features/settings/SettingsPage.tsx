import { ProviderSettings } from "./providers/ProviderSettings";
import { TaskCenter } from "./tasks/TaskCenter";
import { DesktopSettings } from "./desktop/DesktopSettings";
import { BackupSettings } from "./desktop/BackupSettings";
import { AboutNorthstar } from "./desktop/AboutNorthstar";

export function SettingsPage() {
  return <main className="page-shell settings-page" id="main-content" aria-labelledby="settings-title">
    <header><p className="eyebrow">SETTINGS</p><h1 id="settings-title">本机设置</h1><p className="lede">管理你自己的真实数据源、后台任务与本机生命周期。</p></header>
    <ProviderSettings />
    <TaskCenter />
    <BackupSettings />
    {"__TAURI_INTERNALS__" in window && <><DesktopSettings /><AboutNorthstar /></>}
  </main>;
}
