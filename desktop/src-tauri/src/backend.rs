use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use rand::RngCore;
use serde::Serialize;

const SHUTDOWN_CONNECT_TIMEOUT: Duration = Duration::from_millis(750);
const SHUTDOWN_IO_TIMEOUT: Duration = Duration::from_millis(750);
const SHUTDOWN_GRACE_PERIOD: Duration = Duration::from_millis(1500);
const SHUTDOWN_POLL_INTERVAL: Duration = Duration::from_millis(50);
const PROBE_TIMEOUT: Duration = Duration::from_millis(350);

/// Probes an HTTP GET endpoint on a loopback server and returns its numeric status code.
pub fn probe_http_status(
    host: &str,
    port: u16,
    path: &str,
    session_token: Option<&str>,
) -> Option<u16> {
    let host_header = if host.contains(':') && !host.starts_with('[') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    };
    let mut request = format!(
        "GET {path} HTTP/1.1\r\n\
         Host: {host_header}\r\n\
         Connection: close\r\n"
    );
    if let Some(tok) = session_token.filter(|s| !s.is_empty()) {
        request.push_str(&format!("X-Session-Token: {tok}\r\n"));
    }
    request.push_str("\r\n");

    let addrs = format!("{host}:{port}").to_socket_addrs().ok()?;
    for addr in addrs {
        if let Ok(mut stream) = TcpStream::connect_timeout(&addr, PROBE_TIMEOUT) {
            let _ = stream.set_write_timeout(Some(PROBE_TIMEOUT));
            let _ = stream.set_read_timeout(Some(PROBE_TIMEOUT));
            if stream.write_all(request.as_bytes()).is_ok() {
                let _ = stream.flush();
                let mut buf = [0u8; 256];
                if let Ok(n) = stream.read(&mut buf) {
                    if n > 0 {
                        let text = String::from_utf8_lossy(&buf[..n]);
                        let first_line = text.lines().next()?;
                        let mut parts = first_line.split_whitespace();
                        let _http_ver = parts.next()?;
                        if let Ok(code) = parts.next()?.parse::<u16>() {
                            return Some(code);
                        }
                    }
                }
            }
        }
    }
    None
}

/// Finds an available loopback TCP port starting from `preferred`, scanning up to
/// `preferred + 32` before falling back to an OS-assigned ephemeral port (`:0`).
pub fn pick_available_loopback_port(host: &str, preferred: u16) -> Result<u16, String> {
    for offset in 0..=32u16 {
        let candidate = match preferred.checked_add(offset) {
            Some(p) if p > 0 => p,
            _ => continue,
        };
        if TcpListener::bind((host, candidate)).is_ok() {
            return Ok(candidate);
        }
    }
    let listener = TcpListener::bind((host, 0))
        .map_err(|err| format!("Failed to bind fallback loopback port on {host}: {err}"))?;
    listener
        .local_addr()
        .map(|addr| addr.port())
        .map_err(|err| format!("Failed to inspect fallback loopback port: {err}"))
}

/// Formats the local HTTP/1.1 request sent to FastAPI to trigger graceful lifespan shutdown.
pub fn format_shutdown_http_request(host: &str, port: u16, session_token: &str) -> String {
    let host_header = if host.contains(':') && !host.starts_with('[') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    };
    let mut request = format!(
        "POST /api/v1/system/shutdown HTTP/1.1\r\n\
         Host: {host_header}\r\n\
         Content-Length: 0\r\n\
         Connection: close\r\n"
    );
    if !session_token.is_empty() {
        request.push_str(&format!("X-Session-Token: {session_token}\r\n"));
    }
    request.push_str("\r\n");
    request
}

fn send_shutdown_signal(host: &str, port: u16, session_token: &str) -> bool {
    let request = format_shutdown_http_request(host, port, session_token);
    let Ok(addrs) = format!("{host}:{port}").to_socket_addrs() else {
        return false;
    };
    for addr in addrs {
        if let Ok(mut stream) = TcpStream::connect_timeout(&addr, SHUTDOWN_CONNECT_TIMEOUT) {
            let _ = stream.set_write_timeout(Some(SHUTDOWN_IO_TIMEOUT));
            let _ = stream.set_read_timeout(Some(SHUTDOWN_IO_TIMEOUT));
            if stream.write_all(request.as_bytes()).is_ok() {
                let _ = stream.flush();
                let mut buf = [0u8; 256];
                let _ = stream.read(&mut buf);
                return true;
            }
        }
    }
    false
}

fn wait_for_exit(child: &mut Child, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return true,
            Ok(None) => {
                if Instant::now() >= deadline {
                    return false;
                }
                std::thread::sleep(SHUTDOWN_POLL_INTERVAL);
            }
            Err(_) => return false,
        }
    }
}

fn terminate_process_tree(child: &mut Child) -> &'static str {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;

        let pid = child.id().to_string();
        let taskkill_ok = Command::new("taskkill")
            .args(["/PID", &pid, "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .status()
            .map(|status| status.success())
            .unwrap_or(false);

        if taskkill_ok && wait_for_exit(child, Duration::from_millis(500)) {
            return "Managed backend process tree terminated";
        }
    }

    let _ = child.kill();
    let _ = child.wait();
    "Managed backend killed (fallback)"
}

#[derive(Debug, Clone, Serialize)]
pub struct BackendStatus {
    pub managed: bool,
    pub running: bool,
    pub host: String,
    pub port: u16,
    pub pid: Option<u32>,
    pub reachable: bool,
    pub message: Option<String>,
}

pub struct BackendSupervisor {
    child: Option<Child>,
    host: String,
    port: u16,
    session_token: String,
    last_message: Option<String>,
}

impl Default for BackendSupervisor {
    fn default() -> Self {
        Self::new()
    }
}

impl BackendSupervisor {
    pub fn new() -> Self {
        let mut bytes = [0u8; 32];
        rand::thread_rng().fill_bytes(&mut bytes);
        let session_token = hex::encode(bytes);
        let host = std::env::var("TRADECURSOR_BACKEND_HOST")
            .unwrap_or_else(|_| "127.0.0.1".to_string());
        let port = std::env::var("TRADECURSOR_BACKEND_PORT")
            .ok()
            .and_then(|v| v.parse::<u16>().ok())
            .unwrap_or(8765);

        Self {
            child: None,
            host,
            port,
            session_token,
            last_message: None,
        }
    }

    pub fn session_token(&self) -> &str {
        &self.session_token
    }

    pub fn host(&self) -> &str {
        &self.host
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn is_managed(&self) -> bool {
        self.child.is_some()
    }

    pub fn is_port_reachable(&self) -> bool {
        let addr_str = format!("{}:{}", self.host, self.port);
        if let Ok(addr) = addr_str.parse::<SocketAddr>() {
            return TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_ok();
        }
        false
    }

    fn resolve_backend_dir() -> Option<PathBuf> {
        let cwd = std::env::current_dir().ok()?;
        let candidates = [
            cwd.join("backend"),
            cwd.join("..").join("backend"),
            cwd.join("..").join("..").join("backend"),
        ];
        candidates
            .into_iter()
            .find(|p| p.join("pyproject.toml").is_file())
    }

    pub fn ensure_started(&mut self) -> Result<(), String> {
        if self.child.is_some() {
            return Ok(());
        }
        if std::env::var("TRADECURSOR_DISABLE_AUTO_BACKEND").ok().as_deref() == Some("1") {
            self.last_message = Some("Auto-spawn disabled via env".to_string());
            return Ok(());
        }
        if self.is_port_reachable() {
            // Probe an auth-protected endpoint (/api/v1/portfolio). /api/v1/health is
            // exempt from auth, so only a 200 here proves an unauthenticated dev server
            // is safe to attach to; 401 means a stale process with a mismatched token.
            match probe_http_status(&self.host, self.port, "/api/v1/portfolio", None) {
                Some(200) => {
                    self.last_message = Some(
                        "Attached to existing unauthenticated local backend instance".to_string(),
                    );
                    return Ok(());
                }
                other => {
                    let next_preferred = self.port.saturating_add(1).max(8766);
                    let fallback_port = pick_available_loopback_port(&self.host, next_preferred)?;
                    eprintln!(
                        "[TradeCursor] Port {} occupied (probe status {:?}); spawning managed backend on {}",
                        self.port, other, fallback_port
                    );
                    self.port = fallback_port;
                }
            }
        }

        let backend_dir = match Self::resolve_backend_dir() {
            Some(dir) => dir,
            None => {
                let msg = "backend/ directory not found; start FastAPI separately".to_string();
                self.last_message = Some(msg.clone());
                return Err(msg);
            }
        };

        let mut cmd = Command::new("uv");
        cmd.arg("run")
            .arg("--no-sync")
            .arg("uvicorn")
            .arg("src.api.app:app")
            .arg("--host")
            .arg(&self.host)
            .arg("--port")
            .arg(self.port.to_string())
            .current_dir(&backend_dir)
            .env("TRADECURSOR_SESSION_TOKEN", &self.session_token)
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit());

        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        match cmd.spawn() {
            Ok(child) => {
                self.last_message = Some("Spawned managed FastAPI backend".to_string());
                self.child = Some(child);
                Ok(())
            }
            Err(err) => {
                let msg = format!("Failed to spawn uv backend process: {err}");
                self.last_message = Some(msg.clone());
                Err(msg)
            }
        }
    }

    pub fn status(&mut self) -> BackendStatus {
        let mut pid = None;
        let mut running = false;

        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => {
                    running = true;
                    pid = Some(child.id());
                }
                Ok(Some(status)) => {
                    self.last_message = Some(format!("Backend exited with status {status}"));
                    self.child = None;
                }
                Err(err) => {
                    self.last_message = Some(format!("Failed to query backend process: {err}"));
                }
            }
        }

        let reachable = self.is_port_reachable();
        BackendStatus {
            managed: self.child.is_some(),
            running: running || reachable,
            host: self.host.clone(),
            port: self.port,
            pid,
            reachable,
            message: self.last_message.clone(),
        }
    }

    pub fn stop(&mut self) {
        let Some(mut child) = self.child.take() else {
            return;
        };

        if let Ok(Some(_)) = child.try_wait() {
            self.last_message = Some("Managed backend had already exited".to_string());
            return;
        }

        let _ = send_shutdown_signal(&self.host, self.port, &self.session_token);
        if wait_for_exit(&mut child, SHUTDOWN_GRACE_PERIOD) {
            self.last_message = Some("Managed backend stopped gracefully".to_string());
            return;
        }

        let message = terminate_process_tree(&mut child);
        self.last_message = Some(message.to_string());
    }
}

impl Drop for BackendSupervisor {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generates_64_hex_char_session_token() {
        let a = BackendSupervisor::new();
        let b = BackendSupervisor::new();
        assert_eq!(a.session_token().len(), 64);
        assert!(a.session_token().chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a.session_token(), b.session_token());
    }

    #[test]
    fn formats_shutdown_http_request_with_token() {
        let req = format_shutdown_http_request("127.0.0.1", 8765, "abc123token");
        assert!(req.starts_with("POST /api/v1/system/shutdown HTTP/1.1\r\n"));
        assert!(req.contains("Host: 127.0.0.1:8765\r\n"));
        assert!(req.contains("Content-Length: 0\r\n"));
        assert!(req.contains("Connection: close\r\n"));
        assert!(req.contains("X-Session-Token: abc123token\r\n"));
        assert!(req.ends_with("\r\n\r\n"));
    }

    #[test]
    fn formats_shutdown_http_request_without_token_and_ipv6() {
        let req = format_shutdown_http_request("::1", 9000, "");
        assert!(req.starts_with("POST /api/v1/system/shutdown HTTP/1.1\r\n"));
        assert!(req.contains("Host: [::1]:9000\r\n"));
        assert!(!req.contains("X-Session-Token:"));
        assert!(req.ends_with("\r\n\r\n"));
    }

    #[test]
    fn pick_available_loopback_port_skips_occupied_port() {
        let occupied = TcpListener::bind(("127.0.0.1", 0)).expect("bind occupied listener");
        let busy_port = occupied.local_addr().expect("local addr").port();
        let chosen = pick_available_loopback_port("127.0.0.1", busy_port)
            .expect("choose fallback port");
        assert_ne!(chosen, busy_port);
        assert!(chosen > 0);
    }

    #[test]
    fn fresh_supervisor_is_not_managed() {
        let sup = BackendSupervisor::new();
        assert!(!sup.is_managed());
        assert!(!sup.host().is_empty());
        assert!(sup.port() > 0);
    }
}
