use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use base64::Engine as _;
use serde::Serialize;
use sysinfo::System;

use crate::backend::BackendStatus;
use crate::AppState;

/// Maximum width (in pixels) for captured screen PNGs sent to Vision LLMs.
/// Larger captures are downscaled with aspect ratio preserved via box averaging.
const MAX_CAPTURE_WIDTH: u32 = 1600;
const PNG_MIME_TYPE: &str = "image/png";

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

/// Result returned by native screen capture commands.
///
/// - `data_base64` contains **raw standard base64** PNG bytes with **no**
///   `data:image/png;base64,` URI prefix. Callers building an HTML `<img src>`
///   or OpenAI `image_url` payload should prepend `data:{mime_type};base64,`.
/// - `byte_size` is the length in bytes of the decoded PNG binary payload.
#[derive(Debug, Clone, Serialize)]
pub struct ScreenCaptureResult {
    pub supported: bool,
    pub data_base64: Option<String>,
    pub mime_type: String,
    pub width: u32,
    pub height: u32,
    pub byte_size: usize,
    pub message: String,
}

impl ScreenCaptureResult {
    pub fn unsupported(message: impl Into<String>) -> Self {
        Self {
            supported: false,
            data_base64: None,
            mime_type: String::new(),
            width: 0,
            height: 0,
            byte_size: 0,
            message: message.into(),
        }
    }

    pub fn success(
        data_base64: String,
        mime_type: &str,
        width: u32,
        height: u32,
        byte_size: usize,
        message: impl Into<String>,
    ) -> Self {
        Self {
            supported: true,
            data_base64: Some(data_base64),
            mime_type: mime_type.to_string(),
            width,
            height,
            byte_size,
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CaptureRect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

/// Clamps an optional capture region to the bounds of `virtual_screen`.
/// Returns `None` if `virtual_screen` is empty, requested dimensions are zero,
/// or the requested region does not intersect `virtual_screen`.
pub fn clamp_capture_region(
    virtual_screen: CaptureRect,
    x: Option<i32>,
    y: Option<i32>,
    width: Option<u32>,
    height: Option<u32>,
) -> Option<CaptureRect> {
    if virtual_screen.width == 0 || virtual_screen.height == 0 {
        return None;
    }
    if x.is_none() && y.is_none() && width.is_none() && height.is_none() {
        return Some(virtual_screen);
    }

    let vs_left = i64::from(virtual_screen.x);
    let vs_top = i64::from(virtual_screen.y);
    let vs_right = vs_left + i64::from(virtual_screen.width);
    let vs_bottom = vs_top + i64::from(virtual_screen.height);

    let req_left = x.map(i64::from).unwrap_or(vs_left);
    let req_top = y.map(i64::from).unwrap_or(vs_top);
    let req_right = match width {
        Some(0) => return None,
        Some(w) => req_left + i64::from(w),
        None => vs_right,
    };
    let req_bottom = match height {
        Some(0) => return None,
        Some(h) => req_top + i64::from(h),
        None => vs_bottom,
    };

    let left = req_left.max(vs_left);
    let top = req_top.max(vs_top);
    let right = req_right.min(vs_right);
    let bottom = req_bottom.min(vs_bottom);

    if right <= left || bottom <= top {
        return None;
    }

    Some(CaptureRect {
        x: left as i32,
        y: top as i32,
        width: (right - left) as u32,
        height: (bottom - top) as u32,
    })
}

pub fn compute_target_dimensions(width: u32, height: u32, max_width: u32) -> (u32, u32) {
    if width == 0 || height == 0 || max_width == 0 || width <= max_width {
        return (width, height);
    }
    let new_w = max_width;
    let new_h = ((u64::from(height) * u64::from(new_w) + (u64::from(width) / 2))
        / u64::from(width))
    .max(1) as u32;
    (new_w, new_h)
}

/// Converts a top-down 32-bit BGRA/BGRX pixel buffer into tightly packed RGB,
/// applying area-averaging downscale when `src_w > max_width`.
pub fn bgra_to_rgb_downscaled(
    bgra: &[u8],
    src_w: u32,
    src_h: u32,
    max_width: u32,
) -> Result<(Vec<u8>, u32, u32), String> {
    let expected_len = (src_w as usize)
        .checked_mul(src_h as usize)
        .and_then(|px| px.checked_mul(4))
        .ok_or_else(|| "Capture dimensions overflow buffer size".to_string())?;
    if bgra.len() < expected_len {
        return Err(format!(
            "Capture buffer too small: got {} bytes, expected {expected_len}",
            bgra.len()
        ));
    }
    if src_w == 0 || src_h == 0 {
        return Err("Capture dimensions must be positive".to_string());
    }

    let (dst_w, dst_h) = compute_target_dimensions(src_w, src_h, max_width);
    let mut rgb = Vec::with_capacity((dst_w as usize) * (dst_h as usize) * 3);

    if dst_w == src_w && dst_h == src_h {
        for px in bgra[..expected_len].as_chunks::<4>().0 {
            rgb.push(px[2]); // R
            rgb.push(px[1]); // G
            rgb.push(px[0]); // B
        }
        return Ok((rgb, dst_w, dst_h));
    }

    let sw = u64::from(src_w);
    let sh = u64::from(src_h);
    let dw = u64::from(dst_w);
    let dh = u64::from(dst_h);

    for dy in 0..dst_h {
        let y0 = ((u64::from(dy) * sh) / dh) as usize;
        let y1 = (((u64::from(dy) + 1) * sh).div_ceil(dh))
            .min(sh)
            .max(y0 as u64 + 1) as usize;

        for dx in 0..dst_w {
            let x0 = ((u64::from(dx) * sw) / dw) as usize;
            let x1 = (((u64::from(dx) + 1) * sw).div_ceil(dw))
                .min(sw)
                .max(x0 as u64 + 1) as usize;

            let mut r_sum: u64 = 0;
            let mut g_sum: u64 = 0;
            let mut b_sum: u64 = 0;
            let mut count: u64 = 0;

            for sy in y0..y1 {
                let row_offset = sy * (src_w as usize) * 4;
                for sx in x0..x1 {
                    let idx = row_offset + sx * 4;
                    b_sum += u64::from(bgra[idx]);
                    g_sum += u64::from(bgra[idx + 1]);
                    r_sum += u64::from(bgra[idx + 2]);
                    count += 1;
                }
            }

            rgb.push((r_sum / count) as u8);
            rgb.push((g_sum / count) as u8);
            rgb.push((b_sum / count) as u8);
        }
    }

    Ok((rgb, dst_w, dst_h))
}

pub fn encode_rgb_as_png(rgb: &[u8], width: u32, height: u32) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    {
        let mut encoder = png::Encoder::new(&mut out, width, height);
        encoder.set_color(png::ColorType::Rgb);
        encoder.set_depth(png::BitDepth::Eight);
        encoder.set_compression(png::Compression::Balanced);

        let mut writer = encoder
            .write_header()
            .map_err(|err| format!("Failed to write PNG header: {err}"))?;
        writer
            .write_image_data(rgb)
            .map_err(|err| format!("Failed to encode PNG data: {err}"))?;
    }
    Ok(out)
}

pub fn encode_bgra_capture(
    bgra: &[u8],
    src_w: u32,
    src_h: u32,
    max_width: u32,
    message: impl Into<String>,
) -> ScreenCaptureResult {
    let (rgb, width, height) = match bgra_to_rgb_downscaled(bgra, src_w, src_h, max_width) {
        Ok(res) => res,
        Err(err) => return ScreenCaptureResult::unsupported(err),
    };
    let png_bytes = match encode_rgb_as_png(&rgb, width, height) {
        Ok(bytes) => bytes,
        Err(err) => return ScreenCaptureResult::unsupported(err),
    };
    let byte_size = png_bytes.len();
    let data_base64 = BASE64_STANDARD.encode(&png_bytes);
    ScreenCaptureResult::success(
        data_base64,
        PNG_MIME_TYPE,
        width,
        height,
        byte_size,
        message,
    )
}

/// Normalizes optional file picker extensions (strips leading dots, trims spaces,
/// drops empty items, defaults to `["gguf"]`).
pub fn normalize_file_extensions(extensions: Option<Vec<String>>) -> Vec<String> {
    let cleaned: Vec<String> = extensions
        .unwrap_or_default()
        .into_iter()
        .map(|ext| ext.trim().trim_start_matches('.').to_ascii_lowercase())
        .filter(|ext| !ext.is_empty())
        .collect();
    if cleaned.is_empty() {
        vec!["gguf".to_string()]
    } else {
        cleaned
    }
}

#[cfg(target_os = "windows")]
mod win_capture {
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::ptr;

    use windows_sys::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, GetMonitorInfoW, MonitorFromWindow, ReleaseDC, SelectObject, BITMAPINFO,
        BITMAPINFOHEADER, BI_RGB, CAPTUREBLT, DIB_RGB_COLORS, HBITMAP, HDC, HGDIOBJ, MONITORINFO,
        MONITOR_DEFAULTTOPRIMARY, SRCCOPY,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetSystemMetrics, SM_CXSCREEN, SM_CXVIRTUALSCREEN, SM_CYSCREEN,
        SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
    };

    use super::{encode_bgra_capture, CaptureRect, ScreenCaptureResult, MAX_CAPTURE_WIDTH};

    struct ScreenDc(HDC);
    impl Drop for ScreenDc {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    ReleaseDC(ptr::null_mut(), self.0);
                }
            }
        }
    }

    struct MemoryDc(HDC);
    impl Drop for MemoryDc {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    DeleteDC(self.0);
                }
            }
        }
    }

    struct BitmapHandle(HBITMAP);
    impl Drop for BitmapHandle {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    DeleteObject(self.0 as HGDIOBJ);
                }
            }
        }
    }

    struct SelectedObject {
        dc: HDC,
        prev: HGDIOBJ,
    }
    impl Drop for SelectedObject {
        fn drop(&mut self) {
            if !self.dc.is_null() && !self.prev.is_null() {
                unsafe {
                    SelectObject(self.dc, self.prev);
                }
            }
        }
    }

    pub fn active_monitor_rect() -> Option<CaptureRect> {
        unsafe {
            let hwnd = GetForegroundWindow();
            let monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTOPRIMARY);
            if !monitor.is_null() {
                let mut info: MONITORINFO = zeroed();
                info.cbSize = size_of::<MONITORINFO>() as u32;
                if GetMonitorInfoW(monitor, &mut info) != 0 {
                    let rc = info.rcMonitor;
                    let width = rc.right.saturating_sub(rc.left);
                    let height = rc.bottom.saturating_sub(rc.top);
                    if width > 0 && height > 0 {
                        return Some(CaptureRect {
                            x: rc.left,
                            y: rc.top,
                            width: width as u32,
                            height: height as u32,
                        });
                    }
                }
            }

            let width = GetSystemMetrics(SM_CXSCREEN);
            let height = GetSystemMetrics(SM_CYSCREEN);
            if width > 0 && height > 0 {
                return Some(CaptureRect {
                    x: 0,
                    y: 0,
                    width: width as u32,
                    height: height as u32,
                });
            }
        }
        None
    }

    pub fn virtual_screen_rect() -> Option<CaptureRect> {
        unsafe {
            let x = GetSystemMetrics(SM_XVIRTUALSCREEN);
            let y = GetSystemMetrics(SM_YVIRTUALSCREEN);
            let width = GetSystemMetrics(SM_CXVIRTUALSCREEN);
            let height = GetSystemMetrics(SM_CYVIRTUALSCREEN);
            if width > 0 && height > 0 {
                return Some(CaptureRect {
                    x,
                    y,
                    width: width as u32,
                    height: height as u32,
                });
            }
        }
        active_monitor_rect()
    }

    pub fn capture_rect(rect: CaptureRect, label: &str) -> ScreenCaptureResult {
        if rect.width == 0 || rect.height == 0 {
            return ScreenCaptureResult::unsupported("Capture region must have positive size");
        }

        let Some(buf_len) = (rect.width as usize)
            .checked_mul(rect.height as usize)
            .and_then(|px| px.checked_mul(4))
        else {
            return ScreenCaptureResult::unsupported("Capture region dimensions overflow memory");
        };

        let bgra = unsafe {
            let screen_dc = ScreenDc(GetDC(ptr::null_mut()));
            if screen_dc.0.is_null() {
                return ScreenCaptureResult::unsupported(
                    "Unable to acquire desktop device context (headless or locked session)",
                );
            }

            let mem_dc = MemoryDc(CreateCompatibleDC(screen_dc.0));
            if mem_dc.0.is_null() {
                return ScreenCaptureResult::unsupported(
                    "Unable to create compatible GDI memory context",
                );
            }

            let bitmap = BitmapHandle(CreateCompatibleBitmap(
                screen_dc.0,
                rect.width as i32,
                rect.height as i32,
            ));
            if bitmap.0.is_null() {
                return ScreenCaptureResult::unsupported(
                    "Unable to allocate GDI bitmap for screen capture",
                );
            }

            let prev = SelectObject(mem_dc.0, bitmap.0 as HGDIOBJ);
            if prev.is_null() {
                return ScreenCaptureResult::unsupported("Unable to select capture bitmap into DC");
            }
            let _selected = SelectedObject {
                dc: mem_dc.0,
                prev,
            };

            let blt_ok = BitBlt(
                mem_dc.0,
                0,
                0,
                rect.width as i32,
                rect.height as i32,
                screen_dc.0,
                rect.x,
                rect.y,
                SRCCOPY | CAPTUREBLT,
            );
            if blt_ok == 0 {
                return ScreenCaptureResult::unsupported(
                    "GDI BitBlt failed (desktop may be inaccessible, locked, or headless)",
                );
            }

            let mut bmi: BITMAPINFO = zeroed();
            bmi.bmiHeader = BITMAPINFOHEADER {
                biSize: size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: rect.width as i32,
                // Negative height requests a top-down DIB so rows need no vertical flip.
                biHeight: -(rect.height as i32),
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                ..zeroed()
            };

            let mut pixels = vec![0u8; buf_len];
            let rows_copied = GetDIBits(
                mem_dc.0,
                bitmap.0,
                0,
                rect.height,
                pixels.as_mut_ptr() as *mut c_void,
                &mut bmi,
                DIB_RGB_COLORS,
            );
            if rows_copied == 0 {
                return ScreenCaptureResult::unsupported("GDI GetDIBits failed to read pixels");
            }
            pixels
        };

        let message = format!(
            "Captured {label} ({}x{} px -> max width {MAX_CAPTURE_WIDTH} px PNG)",
            rect.width, rect.height
        );
        encode_bgra_capture(&bgra, rect.width, rect.height, MAX_CAPTURE_WIDTH, message)
    }
}

fn capture_active_screen_sync() -> ScreenCaptureResult {
    #[cfg(target_os = "windows")]
    {
        match win_capture::active_monitor_rect() {
            Some(rect) => win_capture::capture_rect(rect, "active screen"),
            None => ScreenCaptureResult::unsupported(
                "No active display detected (headless or locked session)",
            ),
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        ScreenCaptureResult::unsupported(
            "Native GDI screen capture is currently implemented for Windows only",
        )
    }
}

fn capture_screen_region_sync(
    x: Option<i32>,
    y: Option<i32>,
    width: Option<u32>,
    height: Option<u32>,
) -> ScreenCaptureResult {
    if x.is_none() && y.is_none() && width.is_none() && height.is_none() {
        return capture_active_screen_sync();
    }

    #[cfg(target_os = "windows")]
    {
        let Some(virtual_screen) = win_capture::virtual_screen_rect() else {
            return ScreenCaptureResult::unsupported(
                "No virtual display detected (headless or locked session)",
            );
        };
        let Some(rect) = clamp_capture_region(virtual_screen, x, y, width, height) else {
            return ScreenCaptureResult::unsupported(
                "Requested capture region is empty or outside the visible screen bounds",
            );
        };
        win_capture::capture_rect(rect, "screen region")
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (x, y, width, height);
        ScreenCaptureResult::unsupported(
            "Native GDI screen capture is currently implemented for Windows only",
        )
    }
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

#[derive(Debug, Clone, Serialize)]
pub struct BackendConnectionInfo {
    pub base_url: String,
    pub host: String,
    pub port: u16,
    pub managed: bool,
    pub has_token: bool,
}

#[tauri::command]
pub fn get_backend_connection(
    state: tauri::State<'_, AppState>,
) -> Result<BackendConnectionInfo, String> {
    let guard = state
        .backend
        .lock()
        .map_err(|_| "Backend state lock poisoned".to_string())?;
    let host = guard.host().to_string();
    let port = guard.port();
    let managed = guard.is_managed();
    let has_token = managed && !guard.session_token().is_empty();
    let base_url = if host.contains(':') && !host.starts_with('[') {
        format!("http://[{host}]:{port}")
    } else {
        format!("http://{host}:{port}")
    };
    Ok(BackendConnectionInfo {
        base_url,
        host,
        port,
        managed,
        has_token,
    })
}

#[tauri::command]
pub fn get_session_token(state: tauri::State<'_, AppState>) -> Result<Option<String>, String> {
    let guard = state
        .backend
        .lock()
        .map_err(|_| "Backend state lock poisoned".to_string())?;
    // Only expose the session token when Tauri spawned and owns the backend process.
    // Attaching to an external unauthenticated dev server must never send a mismatched token.
    if guard.is_managed() && !guard.session_token().is_empty() {
        return Ok(Some(guard.session_token().to_string()));
    }
    Ok(None)
}

/// Captures the monitor containing the active foreground window (falling back to primary screen).
/// Returns raw base64 PNG bytes in `data_base64` (no `data:` URI prefix).
#[tauri::command]
pub async fn capture_active_screen() -> ScreenCaptureResult {
    match tauri::async_runtime::spawn_blocking(capture_active_screen_sync).await {
        Ok(result) => result,
        Err(err) => ScreenCaptureResult::unsupported(format!("Screen capture task failed: {err}")),
    }
}

/// Captures a specific desktop region clamped to the virtual screen bounds.
/// If all parameters are omitted, captures the active monitor.
#[tauri::command]
pub async fn capture_screen_region(
    x: Option<i32>,
    y: Option<i32>,
    width: Option<u32>,
    height: Option<u32>,
) -> ScreenCaptureResult {
    match tauri::async_runtime::spawn_blocking(move || {
        capture_screen_region_sync(x, y, width, height)
    })
    .await
    {
        Ok(result) => result,
        Err(err) => ScreenCaptureResult::unsupported(format!("Region capture task failed: {err}")),
    }
}

/// Backward-compatible alias delegating to `capture_active_screen`.
#[tauri::command]
pub async fn capture_window_snapshot() -> ScreenCaptureResult {
    capture_active_screen().await
}

/// Opens a native OS file picker dialog defaulting to `.gguf` model files.
/// Returns `Ok(Some(path))` when a file is chosen, or `Ok(None)` when cancelled.
#[tauri::command]
pub async fn pick_local_model_file(
    title: Option<String>,
    extensions: Option<Vec<String>>,
) -> Result<Option<String>, String> {
    let dialog_title = title
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "Select Local Model File (.gguf)".to_string());
    let exts = normalize_file_extensions(extensions);

    tauri::async_runtime::spawn_blocking(move || {
        let filter_name = if exts.len() == 1 && exts[0] == "gguf" {
            "GGUF Model Files"
        } else {
            "Model Files"
        };
        let ext_refs: Vec<&str> = exts.iter().map(String::as_str).collect();
        let selected = rfd::FileDialog::new()
            .set_title(&dialog_title)
            .add_filter(filter_name, &ext_refs)
            .pick_file();
        selected.map(|path| path.to_string_lossy().into_owned())
    })
    .await
    .map_err(|err| format!("File picker dialog task failed: {err}"))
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
    fn screen_capture_result_serializes_expected_json_shape() {
        let res = ScreenCaptureResult::success(
            "AAAA".to_string(),
            PNG_MIME_TYPE,
            640,
            360,
            3,
            "ok".to_string(),
        );
        let value = serde_json::to_value(&res).expect("serialize ScreenCaptureResult");
        assert_eq!(value["supported"], true);
        assert_eq!(value["data_base64"], "AAAA");
        assert_eq!(value["mime_type"], "image/png");
        assert_eq!(value["width"], 640);
        assert_eq!(value["height"], 360);
        assert_eq!(value["byte_size"], 3);
        assert_eq!(value["message"], "ok");

        let unsupported = ScreenCaptureResult::unsupported("no desktop");
        let uval = serde_json::to_value(&unsupported).expect("serialize unsupported result");
        assert_eq!(uval["supported"], false);
        assert!(uval["data_base64"].is_null());
        assert_eq!(uval["mime_type"], "");
        assert_eq!(uval["byte_size"], 0);
        assert_eq!(uval["message"], "no desktop");
    }

    #[test]
    fn clamp_capture_region_handles_multimonitor_and_edge_cases() {
        let vs = CaptureRect {
            x: -1920,
            y: 0,
            width: 3840,
            height: 1080,
        };

        // Omitted params return the entire virtual screen passed in.
        assert_eq!(clamp_capture_region(vs, None, None, None, None), Some(vs));

        // Negative coordinate region on secondary monitor.
        assert_eq!(
            clamp_capture_region(vs, Some(-1000), Some(100), Some(500), Some(400)),
            Some(CaptureRect {
                x: -1000,
                y: 100,
                width: 500,
                height: 400,
            })
        );

        // Partial overlap gets clamped cleanly to bounds.
        assert_eq!(
            clamp_capture_region(vs, Some(1500), Some(-50), Some(800), Some(300)),
            Some(CaptureRect {
                x: 1500,
                y: 0,
                width: 420,
                height: 250,
            })
        );

        // Outside bounds or zero dimensions yield None.
        assert_eq!(
            clamp_capture_region(vs, Some(2500), Some(0), Some(200), Some(200)),
            None
        );
        assert_eq!(
            clamp_capture_region(vs, Some(0), Some(0), Some(0), Some(200)),
            None
        );
        assert_eq!(
            clamp_capture_region(vs, Some(0), Some(0), Some(200), Some(0)),
            None
        );
    }

    #[test]
    fn downscale_and_encode_bgra_produces_valid_png_base64() {
        // 8x4 BGRA image (blue=10, green=20, red=200, alpha=255)
        let src_w = 8u32;
        let src_h = 4u32;
        let mut bgra = Vec::with_capacity((src_w * src_h * 4) as usize);
        for _ in 0..(src_w * src_h) {
            bgra.extend_from_slice(&[10, 20, 200, 255]);
        }

        let res = encode_bgra_capture(&bgra, src_w, src_h, 4, "test");
        assert!(res.supported);
        assert_eq!(res.mime_type, "image/png");
        assert_eq!(res.width, 4);
        assert_eq!(res.height, 2);
        let b64 = res.data_base64.expect("base64 payload");
        assert!(!b64.starts_with("data:"));
        let png_bytes = BASE64_STANDARD.decode(&b64).expect("valid base64");
        assert_eq!(png_bytes.len(), res.byte_size);
        assert_eq!(&png_bytes[..8], b"\x89PNG\r\n\x1a\n");
    }

    #[test]
    fn normalize_file_extensions_defaults_and_strips_dots() {
        assert_eq!(normalize_file_extensions(None), vec!["gguf"]);
        assert_eq!(normalize_file_extensions(Some(vec![])), vec!["gguf"]);
        assert_eq!(
            normalize_file_extensions(Some(vec![
                " .GGUF ".to_string(),
                "bin".to_string(),
                "  ".to_string(),
                ".".to_string(),
            ])),
            vec!["gguf", "bin"]
        );
    }
}
