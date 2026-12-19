use serde::Serialize;
use sysinfo::System;

use crate::backend::BackendStatus;
use crate::AppState;

#[derive(Debug, Clone, Serialize)]
pub struct HardwareSnapshot {
    pub cpu_brand: String,
    pub logical_cores: usize,
    pub physical_cores: Option<usize>,
    pub total_ram_bytes: u64,
    pub used_ram_bytes: u64,
    pub free_ram_bytes: u64,
    pub gpu_note: String,
    pub os_name: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct CaptureStubResult {
    pub supported: bool,
    pub stage: u8,
    pub message: String,
}

#[tauri::command]
pub fn get_system_hardware() -> HardwareSnapshot {
    let mut sys = System::new_all();
    sys.refresh_memory();
    sys.refresh_cpu_all();

    let cpu_brand = sys
        .cpus()
        .first()
        .map(|c| c.brand().to_string())
        .unwrap_or_else(|| "Unknown CPU".to_string());
    let total_ram_bytes = sys.total_memory();
    let used_ram_bytes = sys.used_memory();
    let free_ram_bytes = total_ram_bytes.saturating_sub(used_ram_bytes);

    HardwareSnapshot {
        cpu_brand,
        logical_cores: sys.cpus().len(),
        physical_cores: sys.physical_core_count(),
        total_ram_bytes,
        used_ram_bytes,
        free_ram_bytes,
        gpu_note: "Detailed GPU/VRAM telemetry provided by FastAPI /api/v1/system/hardware"
            .to_string(),
        os_name: System::long_os_version().unwrap_or_else(|| "Windows".to_string()),
    }
}

#[tauri::command]
pub fn get_backend_status(state: tauri::State<'_, AppState>) -> Result<BackendStatus, String> {
    let mut guard = state
        .backend
        .lock()
        .map_err(|_| "Backend state lock poisoned".to_string())?;
    Ok(guard.status())
}

#[tauri::command]
pub fn get_session_token(state: tauri::State<'_, AppState>) -> Result<Option<String>, String> {
    let guard = state
        .backend
        .lock()
        .map_err(|_| "Backend state lock poisoned".to_string())?;
    // Only expose the token to the webview when Tauri actually spawned and owns the backend.
    let mut probe = BackendStatus {
        managed: false,
        running: false,
        host: String::new(),
        port: 0,
        pid: None,
        reachable: false,
        message: None,
    };
    let _ = &mut probe;
    if guard.is_port_reachable() && !guard.session_token().is_empty() {
        return Ok(Some(guard.session_token().to_string()));
    }
    Ok(None)
}

#[tauri::command]
pub fn capture_window_snapshot() -> CaptureStubResult {
    CaptureStubResult {
        supported: false,
        stage: 2,
        message: "Snip-to-Copilot native screen capture activates in Stage 2".to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hardware_snapshot_reports_positive_ram() {
        let snap = get_system_hardware();
        assert!(snap.total_ram_bytes > 0);
        assert!(snap.logical_cores > 0);
    }

    #[test]
    fn capture_stub_is_stage_2() {
        let res = capture_window_snapshot();
        assert!(!res.supported);
        assert_eq!(res.stage, 2);
    }
}
