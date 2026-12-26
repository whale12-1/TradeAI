pub mod backend;
pub mod commands;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use backend::BackendSupervisor;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::Manager;

pub struct AppState {
    pub backend: Mutex<BackendSupervisor>,
    pub minimize_to_tray: AtomicBool,
    pub quitting: AtomicBool,
}

#[tauri::command]
fn set_minimize_to_tray(state: tauri::State<'_, AppState>, enabled: bool) -> bool {
    state.minimize_to_tray.store(enabled, Ordering::Relaxed);
    enabled
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let supervisor = BackendSupervisor::new();
    let app_state = AppState {
        backend: Mutex::new(supervisor),
        minimize_to_tray: AtomicBool::new(true),
        quitting: AtomicBool::new(false),
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            commands::get_system_hardware,
            commands::get_backend_status,
            commands::get_backend_connection,
            commands::get_session_token,
            commands::capture_active_screen,
            commands::capture_screen_region,
            commands::capture_window_snapshot,
            commands::pick_local_model_file,
            set_minimize_to_tray,
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                // Only the main window honors minimize-to-tray; detached module windows close directly.
                if window.label() != "main" {
                    return;
                }
                let app_handle = window.app_handle();
                if let Some(state) = app_handle.try_state::<AppState>() {
                    if !state.quitting.load(Ordering::Relaxed)
                        && state.minimize_to_tray.load(Ordering::Relaxed)
                    {
                        api.prevent_close();
                        let _ = window.hide();
                        return;
                    }
                }
                // Main window is actually closing — close all detached module windows cleanly.
                for (label, secondary) in app_handle.webview_windows() {
                    if label != "main" {
                        let _ = secondary.close();
                    }
                }
            }
        })
        .setup(|app| {
            let state = app.state::<AppState>();
            if let Ok(mut guard) = state.backend.lock() {
                if let Err(err) = guard.ensure_started() {
                    eprintln!("[TradeCursor] backend supervisor notice: {err}");
                }
            }

            // Windows system tray icon so closing the window keeps Autopilot bots alive.
            let open_item = MenuItem::with_id(app, "open", "Открыть TradeCursor", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Выход", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_item, &quit_item])?;

            let mut tray_builder = TrayIconBuilder::with_id("tradecursor-tray")
                .menu(&menu)
                .tooltip("TradeCursor — терминал и автопилот")
                .show_menu_on_left_click(false)
                .on_menu_event(|app_handle, event| match event.id.as_ref() {
                    "open" => {
                        if let Some(window) = app_handle.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                    "quit" => {
                        if let Some(state) = app_handle.try_state::<AppState>() {
                            state.quitting.store(true, Ordering::Relaxed);
                        }
                        app_handle.exit(0);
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
                        let app_handle = tray.app_handle();
                        if let Some(window) = app_handle.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                });

            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let _ = tray_builder.build(app);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building TradeCursor Tauri application");

    app.run(|app_handle, event| {
        if matches!(
            event,
            tauri::RunEvent::Exit | tauri::RunEvent::ExitRequested { .. }
        ) {
            for (label, secondary) in app_handle.webview_windows() {
                if label != "main" {
                    let _ = secondary.close();
                }
            }
            if let Some(state) = app_handle.try_state::<AppState>() {
                if let Ok(mut guard) = state.backend.lock() {
                    guard.stop();
                }
            }
        }
    });
}
