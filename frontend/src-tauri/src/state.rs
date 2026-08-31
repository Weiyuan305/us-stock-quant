use std::{collections::BTreeMap, path::PathBuf, sync::Mutex};

use crate::sidecar::{
    CoreHealth, CoreLaunchRequest, RuntimeConnection, SessionMaterial, SidecarError,
    SidecarSupervisor,
};

#[derive(Clone, Debug)]
pub struct CoreLaunchTemplate {
    pub executable: PathBuf,
    pub runtime: PathBuf,
}

impl CoreLaunchTemplate {
    fn request(&self) -> CoreLaunchRequest {
        CoreLaunchRequest::new(
            self.executable.clone(),
            self.runtime.clone(),
            BTreeMap::new(),
            BTreeMap::from([(
                "news_background_enabled".to_owned(),
                serde_json::Value::Bool(false),
            )]),
        )
    }
}

pub struct DesktopState {
    supervisor: Mutex<SidecarSupervisor>,
    launch: CoreLaunchTemplate,
    quote_task: Mutex<Option<tauri::async_runtime::JoinHandle<()>>>,
}

impl DesktopState {
    pub fn new(launch: CoreLaunchTemplate) -> Self {
        Self {
            supervisor: Mutex::new(SidecarSupervisor::default()),
            launch,
            quote_task: Mutex::new(None),
        }
    }

    pub fn start(&self) -> Result<RuntimeConnection, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .spawn_core(self.launch.request())
    }

    pub fn launch_exists(&self) -> bool {
        self.launch.executable.is_file()
    }

    pub fn restart(&self) -> Result<RuntimeConnection, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .restart_core(self.launch.request())
    }

    pub fn connection(&self) -> Result<RuntimeConnection, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .connection()
    }

    pub fn health(&self) -> CoreHealth {
        self.supervisor
            .lock()
            .map(|item| item.health())
            .unwrap_or(CoreHealth {
                state: crate::sidecar::CoreState::Blocked,
                pid: None,
                generation: 0,
                safe_error_code: Some("core_state_unavailable".to_owned()),
            })
    }

    pub fn stop(&self) -> Result<(), SidecarError> {
        self.stop_quote_stream();
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::ShutdownFailed)?
            .stop_core()
    }

    pub fn session_material(&self) -> Result<SessionMaterial, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .session_material()
    }

    pub fn replace_quote_task(&self, task: tauri::async_runtime::JoinHandle<()>) {
        self.stop_quote_stream();
        if let Ok(mut current) = self.quote_task.lock() {
            *current = Some(task);
        }
    }

    pub fn stop_quote_stream(&self) {
        if let Ok(mut current) = self.quote_task.lock()
            && let Some(task) = current.take()
        {
            task.abort();
        }
    }
}
