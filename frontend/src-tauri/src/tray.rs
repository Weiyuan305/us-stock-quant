use tauri::{
    App, Manager,
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};
use tauri_plugin_opener::OpenerExt;

use crate::{
    lifecycle::{LifecycleState, tray_state},
    state::DesktopState,
};

pub const SHOW_ID: &str = "show";
pub const REFRESH_ID: &str = "refresh";
pub const LOGS_ID: &str = "logs";
pub const QUIT_ID: &str = "quit";

fn show_main(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

pub fn build(app: &App) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, SHOW_ID, "显示 Northstar", true, None::<&str>)?;
    let refresh = MenuItem::with_id(app, REFRESH_ID, "立即刷新真实数据", true, None::<&str>)?;
    let logs = MenuItem::with_id(app, LOGS_ID, "打开本机日志", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, QUIT_ID, "完全退出", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show, &refresh, &logs, &quit])?;
    let status = tray_state(&app.state::<DesktopState>().health());
    let mut tray = TrayIconBuilder::with_id("northstar")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .tooltip(format!("Northstar · {status:?}"));
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.on_menu_event(|app, event| match event.id.as_ref() {
        SHOW_ID => show_main(app),
        REFRESH_ID => {
            let app = app.clone();
            tauri::async_runtime::spawn(async move {
                let _ =
                    crate::desktop_task_request(&app, "/api/v1/desktop/tasks/refresh", "{}").await;
            });
        }
        LOGS_ID => {
            if let Ok(home) = app.path().home_dir() {
                let logs = home.join("Library/Logs/Northstar");
                let _ = app.opener().open_path(logs.to_string_lossy(), None::<&str>);
            }
        }
        QUIT_ID => {
            let lifecycle = app.state::<LifecycleState>();
            if lifecycle.begin_quit() {
                let _ = app.state::<DesktopState>().stop();
                app.exit(0);
            }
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
    Ok(())
}
