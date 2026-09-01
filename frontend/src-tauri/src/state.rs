use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{Arc, Mutex},
};

use secrecy::SecretString;

use crate::keychain::{
    MacKeychainStore, SecretReceipt, SecretStore, account_name, all_secret_accounts, delete_secret,
    load_launch_secrets, restore_secret, save_secret,
};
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
    fn request(&self, secrets: BTreeMap<String, SecretString>) -> CoreLaunchRequest {
        CoreLaunchRequest::new(
            self.executable.clone(),
            self.runtime.clone(),
            secrets,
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
    secret_store: Arc<dyn SecretStore>,
    quote_task: Mutex<Option<tauri::async_runtime::JoinHandle<()>>>,
}

impl DesktopState {
    pub fn new(launch: CoreLaunchTemplate) -> Self {
        Self {
            supervisor: Mutex::new(SidecarSupervisor::default()),
            launch,
            secret_store: Arc::new(MacKeychainStore),
            quote_task: Mutex::new(None),
        }
    }

    #[cfg(test)]
    pub fn with_dependencies(
        launch: CoreLaunchTemplate,
        secret_store: Arc<dyn SecretStore>,
        supervisor: SidecarSupervisor,
    ) -> Self {
        Self {
            supervisor: Mutex::new(supervisor),
            launch,
            secret_store,
            quote_task: Mutex::new(None),
        }
    }

    fn request(&self) -> Result<CoreLaunchRequest, SidecarError> {
        let secrets = load_launch_secrets(self.secret_store.as_ref())
            .map_err(|_| SidecarError::SecretStoreUnavailable)?;
        Ok(self.launch.request(secrets))
    }

    pub fn start(&self) -> Result<RuntimeConnection, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .spawn_core(self.request()?)
    }

    pub fn launch_exists(&self) -> bool {
        self.launch.executable.is_file()
    }

    pub fn restart(&self) -> Result<RuntimeConnection, SidecarError> {
        self.supervisor
            .lock()
            .map_err(|_| SidecarError::RuntimeUnavailable)?
            .restart_core(self.request()?)
    }

    pub fn save_provider_secret(
        &self,
        provider_id: &str,
        field: &str,
        value: SecretString,
    ) -> Result<SecretReceipt, SidecarError> {
        let account =
            account_name(provider_id, field).map_err(|_| SidecarError::SecretTargetInvalid)?;
        let previous = self
            .secret_store
            .get(&account)
            .map_err(|_| SidecarError::SecretStoreUnavailable)?;
        let receipt = save_secret(self.secret_store.as_ref(), provider_id, field, value).map_err(
            |error| match error {
                crate::keychain::SecretStoreError::InvalidTarget => {
                    SidecarError::SecretTargetInvalid
                }
                crate::keychain::SecretStoreError::InvalidValue => SidecarError::SecretValueInvalid,
                crate::keychain::SecretStoreError::Unavailable => {
                    SidecarError::SecretStoreUnavailable
                }
            },
        )?;
        if let Err(error) = self.restart() {
            restore_secret(
                self.secret_store.as_ref(),
                provider_id,
                field,
                previous.as_ref(),
            )
            .map_err(|_| SidecarError::SecretRollbackFailed)?;
            return Err(error);
        }
        self.stop_quote_stream();
        Ok(receipt.restarted())
    }

    pub fn delete_provider_secret(
        &self,
        provider_id: &str,
        field: &str,
    ) -> Result<SecretReceipt, SidecarError> {
        let account =
            account_name(provider_id, field).map_err(|_| SidecarError::SecretTargetInvalid)?;
        let previous = self
            .secret_store
            .get(&account)
            .map_err(|_| SidecarError::SecretStoreUnavailable)?;
        let receipt =
            delete_secret(self.secret_store.as_ref(), provider_id, field).map_err(|error| {
                match error {
                    crate::keychain::SecretStoreError::InvalidTarget => {
                        SidecarError::SecretTargetInvalid
                    }
                    crate::keychain::SecretStoreError::InvalidValue => {
                        SidecarError::SecretValueInvalid
                    }
                    crate::keychain::SecretStoreError::Unavailable => {
                        SidecarError::SecretStoreUnavailable
                    }
                }
            })?;
        if let Err(error) = self.restart() {
            restore_secret(
                self.secret_store.as_ref(),
                provider_id,
                field,
                previous.as_ref(),
            )
            .map_err(|_| SidecarError::SecretRollbackFailed)?;
            return Err(error);
        }
        self.stop_quote_stream();
        Ok(receipt.restarted())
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

    pub fn delete_all_provider_secrets(&self) -> Result<usize, SidecarError> {
        let mut removed = 0;
        for account in all_secret_accounts() {
            if self
                .secret_store
                .get(&account)
                .map_err(|_| SidecarError::SecretStoreUnavailable)?
                .is_some()
            {
                self.secret_store
                    .delete(&account)
                    .map_err(|_| SidecarError::SecretStoreUnavailable)?;
                removed += 1;
            }
        }
        Ok(removed)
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

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use secrecy::{ExposeSecret, SecretString};

    use super::*;
    use crate::{
        keychain::{MemorySecretStore, SecretStore},
        sidecar::{HealthProbe, ManagedChild, ProcessSpawner, SpawnRequest},
    };

    struct FakeChild;

    impl ManagedChild for FakeChild {
        fn pid(&self) -> u32 {
            8842
        }

        fn write_stdin(&mut self, _value: &str) -> Result<(), SidecarError> {
            Ok(())
        }

        fn read_readiness(&mut self, _maximum: usize) -> Result<String, SidecarError> {
            Ok(r#"{"event":"ready","pid":8842,"port":43118}"#.to_owned())
        }

        fn stop(&mut self) -> Result<(), SidecarError> {
            Ok(())
        }
    }

    struct FakeSpawner;

    impl ProcessSpawner for FakeSpawner {
        fn spawn(&self, _request: &SpawnRequest) -> Result<Box<dyn ManagedChild>, SidecarError> {
            Ok(Box::new(FakeChild))
        }
    }

    struct SequencedProbe {
        values: Mutex<Vec<bool>>,
    }

    impl HealthProbe for SequencedProbe {
        fn healthy(&self, _base_url: &str, _token: &SecretString) -> Result<bool, SidecarError> {
            Ok(self.values.lock().unwrap().pop().unwrap())
        }
    }

    #[test]
    fn failed_core_replacement_restores_the_previous_keychain_value() {
        let store = Arc::new(MemorySecretStore::default());
        store
            .put("twelve_data.api_key", &SecretString::from("previous-1111"))
            .unwrap();
        let supervisor = SidecarSupervisor::with_dependencies(
            Box::new(FakeSpawner),
            Arc::new(SequencedProbe {
                values: Mutex::new(vec![false, true]),
            }),
        );
        let state = DesktopState::with_dependencies(
            CoreLaunchTemplate {
                executable: PathBuf::from("/tmp/northstar-core"),
                runtime: PathBuf::from("/tmp/Northstar"),
            },
            store.clone(),
            supervisor,
        );
        let original = state.start().unwrap();

        assert!(
            state
                .save_provider_secret(
                    "twelve_data",
                    "api_key",
                    SecretString::from("replacement-2222")
                )
                .is_err()
        );
        assert_eq!(state.connection().unwrap(), original);
        assert_eq!(
            store
                .get("twelve_data.api_key")
                .unwrap()
                .unwrap()
                .expose_secret(),
            "previous-1111"
        );
    }
}
