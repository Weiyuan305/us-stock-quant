#[cfg(not(all(target_os = "macos", target_arch = "aarch64")))]
compile_error!("Northstar Desktop preview supports only macOS Apple Silicon");

use tauri::{
    AppHandle, Manager, Runtime, WebviewUrl, WebviewWindowBuilder, WindowEvent,
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};
use url::Url;

const PREVIEW_SERVICE_URL: &str = "http://127.0.0.1:8000/";

pub(crate) fn parse_preview_service_url(value: &str) -> Result<Url, &'static str> {
    let url = Url::parse(value).map_err(|_| "preview service URL is invalid")?;
    if url.scheme() != "http"
        || url.host_str() != Some("127.0.0.1")
        || url.port_or_known_default() != Some(8000)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("preview service URL must be the fixed Northstar loopback endpoint");
    }
    Ok(url)
}

pub(crate) fn preview_service_url() -> Url {
    parse_preview_service_url(PREVIEW_SERVICE_URL)
        .expect("the compiled Northstar preview service URL must be valid")
}

pub(crate) fn should_restore_on_reopen(has_visible_windows: bool) -> bool {
    !has_visible_windows
}

fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

pub(crate) fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main(app);
        }))
        .setup(|app| {
            WebviewWindowBuilder::new(app, "main", WebviewUrl::External(preview_service_url()))
                .title("Northstar")
                .inner_size(1440.0, 920.0)
                .min_inner_size(1080.0, 720.0)
                .build()?;

            let show = MenuItem::with_id(app, "show", "显示 Northstar", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "完全退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;
            let mut tray = TrayIconBuilder::with_id("northstar")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .tooltip("Northstar · 真实数据研究");
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.on_menu_event(|app, event| match event.id.as_ref() {
                "show" => show_main(app),
                "quit" => app.exit(0),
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
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("Northstar desktop preview failed to build");
    app.run(|app, event| {
        if let tauri::RunEvent::Reopen {
            has_visible_windows,
            ..
        } = event
        {
            if should_restore_on_reopen(has_visible_windows) {
                show_main(app);
            }
        }
    });
}
