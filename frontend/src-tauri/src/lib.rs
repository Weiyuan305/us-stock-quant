pub mod keychain;
pub mod sidecar;
mod state;
mod transport;

pub fn run() {
    desktop_run();
}

use std::path::PathBuf;

use keychain::SecretReceipt;
use secrecy::SecretString;
use serde::Deserialize;
use sidecar::{CoreHealth, RuntimeConnection};
use state::{CoreLaunchTemplate, DesktopState};
use tauri::{
    AppHandle, Manager, Runtime, WindowEvent,
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};
use tauri_plugin_autostart::MacosLauncher;
use transport::{ApiRequest, ApiResponse};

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
            runtime_connection,
            restart_core,
            core_health,
            save_provider_secret,
            delete_provider_secret,
            api_request,
            quote_stream_start,
            quote_stream_stop
        ])
        .setup(|app| {
            let state = DesktopState::new(CoreLaunchTemplate {
                executable: core_binary(app)?,
                runtime: runtime_root(app)?,
            });
            if state.launch_exists() {
                let _ = state.start();
            }
            app.manage(state);

            let show = MenuItem::with_id(app, "show", "显示 Northstar", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "完全退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;
            let mut tray = TrayIconBuilder::with_id("northstar")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .tooltip("Northstar · 正在启动本机核心");
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.on_menu_event(|app, event| match event.id.as_ref() {
                "show" => show_main(app),
                "quit" => {
                    let _ = app.state::<DesktopState>().stop();
                    app.exit(0);
                }
                _ => {}
            })
            .on_tray_icon_event(|tray, event| {
                if let TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                } = event
                {
                    show_main(tray.app_handle());
                }
            })
            .build(app)?;
            show_main(app.handle());
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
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
            let _ = app.state::<DesktopState>().stop();
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::should_restore_on_reopen;

    #[test]
    fn macos_reopen_restores_only_when_all_windows_are_hidden() {
        assert!(should_restore_on_reopen(false));
        assert!(!should_restore_on_reopen(true));
    }
}
