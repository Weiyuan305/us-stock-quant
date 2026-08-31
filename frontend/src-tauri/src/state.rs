use std::{collections::BTreeMap, path::PathBuf, sync::Mutex};

use crate::sidecar::{
    CoreHealth, CoreLaunchRequest, RuntimeConnection, SidecarError, SidecarSupervisor,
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
}

impl DesktopState {
    pub fn new(launch: CoreLaunchTemplate) -> Self {
        Self {
            supervisor: Mutex::new(SidecarSupervisor::default()),
            launch,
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
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::ShutdownFailed)?
            .stop_core()
    }
}
