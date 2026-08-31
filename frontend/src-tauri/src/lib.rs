pub mod build_info;
pub mod keychain;
pub mod lifecycle;
pub mod local_data;
pub mod sidecar;
mod state;
mod transport;
pub mod tray;

pub fn run() {
    desktop_run();
}

use std::io::Write;
use std::path::PathBuf;

use keychain::SecretReceipt;
use lifecycle::{CloseAction, LifecycleState};
use local_data::LocalDataReceipt;
use secrecy::SecretString;
use serde::{Deserialize, Serialize};
use sidecar::{CoreHealth, RuntimeConnection};
use state::{CoreLaunchTemplate, DesktopState};
use tauri::{AppHandle, Manager, Runtime, WindowEvent};
use tauri_plugin_autostart::MacosLauncher;
use tauri_plugin_autostart::ManagerExt as AutostartManagerExt;
use tauri_plugin_opener::OpenerExt;
use transport::{ApiRequest, ApiResponse};

#[tauri::command]
fn get_build_info() -> Result<build_info::BuildInfo, String> {
    build_info::BuildInfo::embedded()
}

fn frontend_ready_event() -> &'static str {
    r#"{"event":"frontend_ready"}"#
}

#[tauri::command]
fn frontend_ready(app: AppHandle) -> bool {
    println!("{}", frontend_ready_event());
    let _ = std::io::stdout().flush();
    if should_show_on_frontend_ready(std::env::args()) {
        show_main(&app);
    }
    true
}

#[tauri::command]
fn open_release_page(app: AppHandle) -> Result<(), String> {
    app.opener()
        .open_url(build_info::RELEASE_PAGE_URL, None::<&str>)
        .map_err(|_| "desktop_release_page_unavailable".to_owned())
}

fn safe_error(error: sidecar::SidecarError) -> String {
    match error {
        sidecar::SidecarError::RuntimeUnavailable => "desktop_runtime_unavailable",
        sidecar::SidecarError::HealthFailed => "desktop_core_unhealthy",
        sidecar::SidecarError::ShutdownFailed => "desktop_core_shutdown_failed",
        sidecar::SidecarError::SecretTargetInvalid => "provider_secret_target_invalid",
        sidecar::SidecarError::SecretValueInvalid => "provider_secret_value_invalid",
        sidecar::SidecarError::SecretStoreUnavailable => "provider_keychain_unavailable",
        sidecar::SidecarError::SecretRollbackFailed => "provider_secret_rollback_failed",
        _ => "desktop_core_start_failed",
    }
    .to_owned()
}

#[tauri::command]
fn runtime_connection(state: tauri::State<'_, DesktopState>) -> Result<RuntimeConnection, String> {
    state.connection().map_err(safe_error)
}

#[tauri::command]
fn restart_core(state: tauri::State<'_, DesktopState>) -> Result<RuntimeConnection, String> {
    state.restart().map_err(safe_error)
}

#[tauri::command]
fn core_health(state: tauri::State<'_, DesktopState>) -> CoreHealth {
    state.health()
}

#[derive(Deserialize)]
struct SaveProviderSecretInput {
    provider_id: String,
    field: String,
    value: String,
}

#[derive(Deserialize)]
struct DeleteProviderSecretInput {
    provider_id: String,
    field: String,
}

#[tauri::command]
fn save_provider_secret(
    state: tauri::State<'_, DesktopState>,
    input: SaveProviderSecretInput,
) -> Result<SecretReceipt, String> {
    state
        .save_provider_secret(
            &input.provider_id,
            &input.field,
            SecretString::from(input.value),
        )
        .map_err(safe_error)
}

#[tauri::command]
fn delete_provider_secret(
    state: tauri::State<'_, DesktopState>,
    input: DeleteProviderSecretInput,
) -> Result<SecretReceipt, String> {
    state
        .delete_provider_secret(&input.provider_id, &input.field)
        .map_err(safe_error)
}

#[tauri::command]
async fn api_request(
    state: tauri::State<'_, DesktopState>,
    method: String,
    path: String,
    body: Option<String>,
) -> Result<ApiResponse, String> {
    let request = ApiRequest::parse(&method, path, body).map_err(str::to_owned)?;
    let session = state.session_material().map_err(safe_error)?;
    transport::send_api_request(session, request)
        .await
        .map_err(str::to_owned)
}

#[tauri::command]
fn quote_stream_start(app: AppHandle, state: tauri::State<'_, DesktopState>) -> Result<(), String> {
    let session = state.session_material().map_err(safe_error)?;
    let task = tauri::async_runtime::spawn(transport::forward_quote_stream(app, session));
    state.replace_quote_task(task);
    Ok(())
}

#[tauri::command]
fn quote_stream_stop(state: tauri::State<'_, DesktopState>) {
    state.stop_quote_stream();
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
struct AutostartStatus {
    enabled: bool,
}

#[tauri::command]
fn autostart_status(app: AppHandle) -> Result<AutostartStatus, String> {
    app.autolaunch()
        .is_enabled()
        .map(|enabled| AutostartStatus { enabled })
        .map_err(|_| "desktop_autostart_unavailable".to_owned())
}

#[tauri::command]
fn set_autostart(app: AppHandle, enabled: bool) -> Result<AutostartStatus, String> {
    let manager = app.autolaunch();
    let result = if enabled {
        manager.enable()
    } else {
        manager.disable()
    };
    result.map_err(|_| "desktop_autostart_unavailable".to_owned())?;
    autostart_status(app)
}

#[tauri::command]
fn show_main_window(app: AppHandle) {
    show_main(&app);
}

#[tauri::command]
fn show_logs(app: AppHandle) -> Result<(), String> {
    let logs = app
        .path()
        .home_dir()
        .map_err(|_| "desktop_logs_unavailable".to_owned())?
        .join("Library/Logs/Northstar");
    app.opener()
        .open_path(logs.to_string_lossy(), None::<&str>)
        .map_err(|_| "desktop_logs_unavailable".to_owned())
}

pub(crate) async fn desktop_task_request(
    app: &AppHandle,
    path: &str,
    body: &str,
) -> Result<ApiResponse, String> {
    let session = app
        .state::<DesktopState>()
        .session_material()
        .map_err(safe_error)?;
    let request =
        ApiRequest::parse("POST", path.to_owned(), Some(body.to_owned())).map_err(str::to_owned)?;
    transport::send_api_request(session, request)
        .await
        .map_err(str::to_owned)
}

#[tauri::command]
async fn refresh_now(app: AppHandle) -> Result<(), String> {
    let response = desktop_task_request(&app, "/api/v1/desktop/tasks/refresh", "{}").await?;
    if (200..300).contains(&response.status) {
        Ok(())
    } else {
        Err("desktop_refresh_failed".to_owned())
    }
}

#[tauri::command]
fn quit_northstar(
    app: AppHandle,
    lifecycle: tauri::State<'_, LifecycleState>,
    state: tauri::State<'_, DesktopState>,
) -> Result<(), String> {
    if lifecycle.begin_quit() {
        state.stop().map_err(safe_error)?;
        app.exit(0);
    }
    Ok(())
}

#[tauri::command]
fn delete_all_local_data(
    app: AppHandle,
    state: tauri::State<'_, DesktopState>,
    confirmation: String,
) -> Result<LocalDataReceipt, String> {
    if confirmation != local_data::CONFIRMATION {
        return Err("local data confirmation is invalid".to_owned());
    }
    let home = app
        .path()
        .home_dir()
        .map_err(|_| "local_data_path_unavailable")?;
    let runtime = home.join("Library/Application Support/Northstar");
    let logs = home.join("Library/Logs/Northstar");
    state.stop().map_err(safe_error)?;
    let keychain_items_removed = state.delete_all_provider_secrets().map_err(safe_error)?;
    let directories_removed = local_data::delete_roots(&confirmation, &home, &runtime, &logs)
        .map_err(|error| error.to_string())?;
    Ok(LocalDataReceipt {
        directories_removed,
        keychain_items_removed,
    })
}

fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn should_restore_on_reopen(has_visible_windows: bool) -> bool {
    !has_visible_windows
}

fn should_show_on_frontend_ready<I, S>(args: I) -> bool
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    !args
        .into_iter()
        .any(|argument| argument.as_ref() == "--background")
}

fn core_binary(app: &tauri::App) -> Result<PathBuf, Box<dyn std::error::Error>> {
    Ok(app
        .path()
        .resource_dir()?
        .join("northstar-core/northstar-core"))
}

fn runtime_root(app: &tauri::App) -> Result<PathBuf, Box<dyn std::error::Error>> {
    Ok(app
        .path()
        .home_dir()?
        .join("Library/Application Support/Northstar"))
}

fn desktop_run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main(app);
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            Some(vec!["--background"]),
        ))
        .invoke_handler(tauri::generate_handler![
            frontend_ready,
            get_build_info,
            open_release_page,
            runtime_connection,
            restart_core,
            core_health,
            save_provider_secret,
            delete_provider_secret,
            api_request,
            quote_stream_start,
            quote_stream_stop,
            autostart_status,
            set_autostart,
            show_main_window,
            show_logs,
            refresh_now,
            quit_northstar,
            delete_all_local_data
        ])
        .setup(|app| {
            let state = DesktopState::new(CoreLaunchTemplate {
                executable: core_binary(app)?,
                runtime: runtime_root(app)?,
            });
            if state.launch_exists() {
                if let Err(error) = state.start() {
                    eprintln!("Northstar Core startup blocked: {}", safe_error(error));
                }
            } else {
                eprintln!("Northstar Core startup blocked: desktop_core_binary_unavailable");
            }
            app.manage(state);
            app.manage(LifecycleState::default());
            tray::build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.state::<LifecycleState>().close_action() == CloseAction::Hide {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("Northstar desktop failed to build");
    app.run(|app, event| match event {
        tauri::RunEvent::Reopen {
            has_visible_windows,
            ..
        } if should_restore_on_reopen(has_visible_windows) => show_main(app),
        tauri::RunEvent::Exit => {
            app.state::<LifecycleState>().begin_quit();
            let _ = app.state::<DesktopState>().stop();
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::{frontend_ready_event, should_restore_on_reopen, should_show_on_frontend_ready};

    #[test]
    fn macos_reopen_restores_only_when_all_windows_are_hidden() {
        assert!(should_restore_on_reopen(false));
        assert!(!should_restore_on_reopen(true));
    }

    #[test]
    fn frontend_ready_event_is_fixed_and_contains_no_runtime_data() {
        assert_eq!(frontend_ready_event(), r#"{"event":"frontend_ready"}"#);
    }

    #[test]
    fn frontend_ready_shows_interactive_launches_but_not_background_launches() {
        assert!(should_show_on_frontend_ready(["northstar-desktop"]));
        assert!(!should_show_on_frontend_ready([
            "northstar-desktop",
            "--background",
        ]));
    }
}
