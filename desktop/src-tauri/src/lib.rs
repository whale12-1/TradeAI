pub mod backend;
pub mod commands;

use std::sync::Mutex;

use backend::BackendSupervisor;
use tauri::Manager;

pub struct AppState {
    pub backend: Mutex<BackendSupervisor>,
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let supervisor = BackendSupervisor::new();
    let app_state = AppState {
        backend: Mutex::new(supervisor),
    };

    let app = tauri::Builder::default()
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            commands::get_system_hardware,
            commands::get_backend_status,
            commands::get_session_token,
            commands::capture_active_screen,
            commands::capture_screen_region,
            commands::capture_window_snapshot,
            commands::pick_local_model_file,
        ])
        .setup(|app| {
            let state = app.state::<AppState>();
            if let Ok(mut guard) = state.backend.lock() {
                if let Err(err) = guard.ensure_started() {
                    eprintln!("[TradeCursor] backend supervisor notice: {err}");
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building TradeCursor Tauri application");

    app.run(|app_handle, event| {
        if matches!(
            event,
            tauri::RunEvent::Exit | tauri::RunEvent::ExitRequested { .. }
        ) {
            if let Some(state) = app_handle.try_state::<AppState>() {
                if let Ok(mut guard) = state.backend.lock() {
                    guard.stop();
                }
            }
        }
    });
}
