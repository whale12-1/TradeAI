use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use rand::RngCore;
use serde::Serialize;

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
            self.last_message = Some("Attached to existing local backend instance".to_string());
            return Ok(());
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
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
            self.last_message = Some("Managed backend stopped cleanly".to_string());
        }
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
}
