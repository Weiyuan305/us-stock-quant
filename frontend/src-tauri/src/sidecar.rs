use std::{
    collections::BTreeMap,
    fmt,
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    sync::{Arc, mpsc},
    thread,
    time::{Duration, Instant},
};

use base64::{Engine as _, engine::general_purpose::URL_SAFE_NO_PAD};
use reqwest::{StatusCode, blocking::Client, redirect::Policy};
use secrecy::{ExposeSecret, SecretString};
use serde::{Deserialize, Serialize};
use thiserror::Error;
use zeroize::Zeroize;

const MAX_READINESS_BYTES: usize = 4096;
const READINESS_TIMEOUT: Duration = Duration::from_secs(20);
const HEALTH_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpawnRequest {
    pub program: PathBuf,
    pub arguments: Vec<String>,
    pub clear_environment: bool,
}

pub trait ManagedChild: Send {
    fn pid(&self) -> u32;
    fn write_stdin(&mut self, value: &str) -> Result<(), SidecarError>;
    fn read_readiness(&mut self, maximum: usize) -> Result<String, SidecarError>;
    fn stop(&mut self) -> Result<(), SidecarError>;
}

pub trait ProcessSpawner: Send + Sync {
    fn spawn(&self, request: &SpawnRequest) -> Result<Box<dyn ManagedChild>, SidecarError>;
}

pub trait HealthProbe: Send + Sync {
    fn healthy(&self, base_url: &str, token: &SecretString) -> Result<bool, SidecarError>;
}

#[derive(Debug, Error, Clone, Copy, PartialEq, Eq)]
pub enum SidecarError {
    #[error("core process could not be started")]
    SpawnFailed,
    #[error("core launch input could not be delivered")]
    StdinFailed,
    #[error("core readiness response was unavailable")]
    ReadinessUnavailable,
    #[error("core readiness response was invalid")]
    ReadinessInvalid,
    #[error("core health check failed")]
    HealthFailed,
    #[error("core shutdown failed")]
    ShutdownFailed,
    #[error("desktop runtime is not ready")]
    RuntimeUnavailable,
    #[error("provider secret target is invalid")]
    SecretTargetInvalid,
    #[error("provider secret value is invalid")]
    SecretValueInvalid,
    #[error("macOS Keychain is unavailable")]
    SecretStoreUnavailable,
    #[error("provider secret rollback failed")]
    SecretRollbackFailed,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct RuntimeConnection {
    pub base_url: String,
    pub websocket_base_url: String,
    pub token_generation: u64,
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CoreState {
    Starting,
    Ready,
    Blocked,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct CoreHealth {
    pub state: CoreState,
    pub pid: Option<u32>,
    pub generation: u64,
    pub safe_error_code: Option<String>,
}

pub struct CoreLaunchRequest {
    executable: PathBuf,
    runtime: PathBuf,
    secrets: BTreeMap<String, SecretString>,
    non_secret: BTreeMap<String, serde_json::Value>,
}

impl CoreLaunchRequest {
    pub fn new(
        executable: PathBuf,
        runtime: PathBuf,
        secrets: BTreeMap<String, SecretString>,
        non_secret: BTreeMap<String, serde_json::Value>,
    ) -> Self {
        Self {
            executable,
            runtime,
            secrets,
            non_secret,
        }
    }
}

impl fmt::Debug for CoreLaunchRequest {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("CoreLaunchRequest")
            .field("executable", &self.executable)
            .field("runtime", &self.runtime)
            .field(
                "secrets",
                &format_args!("<redacted:{}>", self.secrets.len()),
            )
            .field("non_secret", &self.non_secret.keys().collect::<Vec<_>>())
            .finish()
    }
}

struct DesktopSession {
    token: SecretString,
    port: u16,
    pid: u32,
    generation: u64,
}

pub(crate) struct SessionMaterial {
    pub base_url: String,
    pub websocket_base_url: String,
    pub token: SecretString,
}

impl DesktopSession {
    fn connection(&self) -> RuntimeConnection {
        RuntimeConnection {
            base_url: format!("http://127.0.0.1:{}", self.port),
            websocket_base_url: format!("ws://127.0.0.1:{}", self.port),
            token_generation: self.generation,
        }
    }
}

impl fmt::Debug for DesktopSession {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("DesktopSession")
            .field("token", &"<redacted>")
            .field("port", &self.port)
            .field("pid", &self.pid)
            .field("generation", &self.generation)
            .finish()
    }
}

struct OwnedCore {
    child: Box<dyn ManagedChild>,
    session: DesktopSession,
}

pub struct SidecarSupervisor {
    spawner: Box<dyn ProcessSpawner>,
    probe: Arc<dyn HealthProbe>,
    active: Option<OwnedCore>,
    generation: u64,
    safe_error_code: Option<String>,
}

impl fmt::Debug for SidecarSupervisor {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("SidecarSupervisor")
            .field("active", &self.active.as_ref().map(|item| &item.session))
            .field("generation", &self.generation)
            .field("safe_error_code", &self.safe_error_code)
            .finish_non_exhaustive()
    }
}

impl Default for SidecarSupervisor {
    fn default() -> Self {
        Self::with_dependencies(
            Box::new(StdProcessSpawner),
            Arc::new(ReqwestHealthProbe::default()),
        )
    }
}

impl SidecarSupervisor {
    pub fn with_dependencies(
        spawner: Box<dyn ProcessSpawner>,
        probe: Arc<dyn HealthProbe>,
    ) -> Self {
        Self {
            spawner,
            probe,
            active: None,
            generation: 0,
            safe_error_code: None,
        }
    }

    pub fn spawn_core(
        &mut self,
        request: CoreLaunchRequest,
    ) -> Result<RuntimeConnection, SidecarError> {
        let candidate = self.start_candidate(request)?;
        if let Some(mut previous) = self.active.replace(candidate) {
            let _ = previous.child.stop();
        }
        self.safe_error_code = None;
        Ok(self.active.as_ref().unwrap().session.connection())
    }

    pub fn restart_core(
        &mut self,
        request: CoreLaunchRequest,
    ) -> Result<RuntimeConnection, SidecarError> {
        self.spawn_core(request)
    }

    pub fn connection(&self) -> Result<RuntimeConnection, SidecarError> {
        self.active
            .as_ref()
            .map(|item| item.session.connection())
            .ok_or(SidecarError::RuntimeUnavailable)
    }

    pub fn health(&self) -> CoreHealth {
        match self.active.as_ref() {
            Some(item) => CoreHealth {
                state: CoreState::Ready,
                pid: Some(item.session.pid),
                generation: item.session.generation,
                safe_error_code: self.safe_error_code.clone(),
            },
            None => CoreHealth {
                state: CoreState::Blocked,
                pid: None,
                generation: self.generation,
                safe_error_code: self.safe_error_code.clone(),
            },
        }
    }

    pub fn stop_core(&mut self) -> Result<(), SidecarError> {
        if let Some(mut active) = self.active.take() {
            active.child.stop()?;
        }
        Ok(())
    }

    pub(crate) fn session_material(&self) -> Result<SessionMaterial, SidecarError> {
        let active = self
            .active
            .as_ref()
            .ok_or(SidecarError::RuntimeUnavailable)?;
        let connection = active.session.connection();
        Ok(SessionMaterial {
            base_url: connection.base_url,
            websocket_base_url: connection.websocket_base_url,
            token: SecretString::from(active.session.token.expose_secret().to_owned()),
        })
    }

    fn start_candidate(&mut self, request: CoreLaunchRequest) -> Result<OwnedCore, SidecarError> {
        self.generation = self.generation.saturating_add(1);
        let token = generate_token()?;
        let spawn = SpawnRequest {
            program: request.executable.clone(),
            arguments: vec!["desktop-serve".to_owned(), "--launch-stdin".to_owned()],
            clear_environment: true,
        };
        let mut child = self.spawner.spawn(&spawn).map_err(|_| {
            self.safe_error_code = Some("core_spawn_failed".to_owned());
            SidecarError::SpawnFailed
        })?;
        let mut envelope = launch_envelope(&request, &token)?;
        let delivery = child.write_stdin(&envelope);
        envelope.zeroize();
        if delivery.is_err() {
            let _ = child.stop();
            self.safe_error_code = Some("core_stdin_failed".to_owned());
            return Err(SidecarError::StdinFailed);
        }
        let readiness = match child.read_readiness(MAX_READINESS_BYTES) {
            Ok(value) => value,
            Err(_) => {
                let _ = child.stop();
                self.safe_error_code = Some("core_readiness_unavailable".to_owned());
                return Err(SidecarError::ReadinessUnavailable);
            }
        };
        let ready = match parse_readiness(&readiness, child.pid()) {
            Ok(value) => value,
            Err(error) => {
                let _ = child.stop();
                self.safe_error_code = Some("core_readiness_invalid".to_owned());
                return Err(error);
            }
        };
        let session = DesktopSession {
            token,
            port: ready.port,
            pid: ready.pid,
            generation: self.generation,
        };
        let base_url = session.connection().base_url;
        if !self.probe.healthy(&base_url, &session.token)? {
            let _ = child.stop();
            self.safe_error_code = Some("core_health_failed".to_owned());
            return Err(SidecarError::HealthFailed);
        }
        Ok(OwnedCore { child, session })
    }
}

impl Drop for SidecarSupervisor {
    fn drop(&mut self) {
        let _ = self.stop_core();
    }
}

fn generate_token() -> Result<SecretString, SidecarError> {
    let mut bytes = [0_u8; 32];
    getrandom::fill(&mut bytes).map_err(|_| SidecarError::SpawnFailed)?;
    let token = URL_SAFE_NO_PAD.encode(bytes);
    bytes.zeroize();
    Ok(SecretString::from(token))
}

fn launch_envelope(
    request: &CoreLaunchRequest,
    token: &SecretString,
) -> Result<String, SidecarError> {
    let secrets = request
        .secrets
        .iter()
        .map(|(name, value)| (name.clone(), value.expose_secret()))
        .collect::<BTreeMap<_, _>>();
    let value = serde_json::json!({
        "session_token": token.expose_secret(),
        "runtime": request.runtime,
        "secrets": secrets,
        "non_secret": request.non_secret,
    });
    let mut serialized = serde_json::to_string(&value).map_err(|_| SidecarError::StdinFailed)?;
    serialized.push('\n');
    Ok(serialized)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Readiness {
    event: String,
    pid: u32,
    port: u16,
}

fn parse_readiness(value: &str, child_pid: u32) -> Result<Readiness, SidecarError> {
    if value.len() > MAX_READINESS_BYTES || value.lines().count() != 1 {
        return Err(SidecarError::ReadinessInvalid);
    }
    let ready: Readiness =
        serde_json::from_str(value.trim()).map_err(|_| SidecarError::ReadinessInvalid)?;
    if ready.event != "ready" || ready.pid != child_pid || ready.port == 0 {
        return Err(SidecarError::ReadinessInvalid);
    }
    Ok(ready)
}

struct StdProcessSpawner;

impl ProcessSpawner for StdProcessSpawner {
    fn spawn(&self, request: &SpawnRequest) -> Result<Box<dyn ManagedChild>, SidecarError> {
        let mut command = Command::new(&request.program);
        command
            .args(&request.arguments)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        if request.clear_environment {
            command.env_clear();
        }
        let mut child = command.spawn().map_err(|_| SidecarError::SpawnFailed)?;
        let stdin = child.stdin.take().ok_or(SidecarError::SpawnFailed)?;
        let stdout = child.stdout.take().ok_or(SidecarError::SpawnFailed)?;
        Ok(Box::new(StdManagedChild {
            child,
            stdin: Some(stdin),
            stdout: Some(stdout),
        }))
    }
}

struct StdManagedChild {
    child: Child,
    stdin: Option<ChildStdin>,
    stdout: Option<ChildStdout>,
}

impl ManagedChild for StdManagedChild {
    fn pid(&self) -> u32 {
        self.child.id()
    }

    fn write_stdin(&mut self, value: &str) -> Result<(), SidecarError> {
        let mut stdin = self.stdin.take().ok_or(SidecarError::StdinFailed)?;
        stdin
            .write_all(value.as_bytes())
            .and_then(|_| stdin.flush())
            .map_err(|_| SidecarError::StdinFailed)
    }

    fn read_readiness(&mut self, maximum: usize) -> Result<String, SidecarError> {
        let stdout = self
            .stdout
            .take()
            .ok_or(SidecarError::ReadinessUnavailable)?;
        let (sender, receiver) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            let result = reader.read_line(&mut line).map(|_| line);
            let _ = sender.send(result);
        });
        let line = receiver
            .recv_timeout(READINESS_TIMEOUT)
            .map_err(|_| SidecarError::ReadinessUnavailable)?
            .map_err(|_| SidecarError::ReadinessUnavailable)?;
        if line.len() > maximum {
            return Err(SidecarError::ReadinessInvalid);
        }
        Ok(line)
    }

    fn stop(&mut self) -> Result<(), SidecarError> {
        if self
            .child
            .try_wait()
            .map_err(|_| SidecarError::ShutdownFailed)?
            .is_none()
        {
            self.child
                .kill()
                .map_err(|_| SidecarError::ShutdownFailed)?;
        }
        self.child
            .wait()
            .map_err(|_| SidecarError::ShutdownFailed)?;
        Ok(())
    }
}

struct ReqwestHealthProbe {
    client: Client,
}

impl Default for ReqwestHealthProbe {
    fn default() -> Self {
        let client = Client::builder()
            .redirect(Policy::none())
            .connect_timeout(Duration::from_secs(1))
            .timeout(Duration::from_secs(2))
            .build()
            .expect("the fixed desktop health client configuration must be valid");
        Self { client }
    }
}

impl HealthProbe for ReqwestHealthProbe {
    fn healthy(&self, base_url: &str, token: &SecretString) -> Result<bool, SidecarError> {
        let deadline = Instant::now() + HEALTH_TIMEOUT;
        let url = format!("{base_url}/api/v1/health");
        while Instant::now() < deadline {
            match self
                .client
                .get(&url)
                .header("X-Northstar-Session", token.expose_secret())
                .send()
            {
                Ok(response) if response.status() == StatusCode::OK => return Ok(true),
                Ok(_) | Err(_) => thread::sleep(Duration::from_millis(100)),
            }
        }
        Ok(false)
    }
}
