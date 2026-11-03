use std::{collections::BTreeMap, fmt, sync::Mutex};

use secrecy::{ExposeSecret, SecretString};
use security_framework::os::macos::keychain::SecKeychain;
use serde::Serialize;
use thiserror::Error;

const SERVICE: &str = "com.northstar.desktop.provider";
const MAX_SECRET_BYTES: usize = 16 * 1024;
const ITEM_NOT_FOUND: i32 = -25_300;

const SECRET_SPECS: &[(&str, &str, &str)] = &[
    ("alpaca", "api_key_id", "alpaca_api_key"),
    ("alpaca", "secret_key", "alpaca_secret_key"),
    ("twelve_data", "api_key", "twelve_data_api_key"),
    ("finnhub", "api_key", "finnhub_api_key"),
    ("massive", "api_key", "massive_api_key"),
    ("sec", "user_agent", "sec_user_agent"),
    ("marketaux", "api_token", "marketaux_api_token"),
    ("alpha_vantage", "api_key", "alpha_vantage_api_key"),
    ("openai_compatible", "api_key", "news_ai_api_key"),
    ("ffiec_pws", "token", "ffiec_pws_token"),
];

pub fn all_secret_accounts() -> Vec<String> {
    SECRET_SPECS
        .iter()
        .filter_map(|(provider, field, _)| account_name(provider, field).ok())
        .collect()
}

#[derive(Debug, Error, Clone, Copy, PartialEq, Eq)]
pub enum SecretStoreError {
    #[error("provider secret target is invalid")]
    InvalidTarget,
    #[error("provider secret value is invalid")]
    InvalidValue,
    #[error("macOS Keychain is unavailable")]
    Unavailable,
}

pub trait SecretStore: Send + Sync {
    fn put(&self, account: &str, value: &SecretString) -> Result<(), SecretStoreError>;
    fn get(&self, account: &str) -> Result<Option<SecretString>, SecretStoreError>;
    fn delete(&self, account: &str) -> Result<(), SecretStoreError>;
}

#[derive(Default)]
pub struct MemorySecretStore {
    values: Mutex<BTreeMap<String, String>>,
}

impl fmt::Debug for MemorySecretStore {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        let count = self.values.lock().map(|items| items.len()).unwrap_or(0);
        formatter
            .debug_struct("MemorySecretStore")
            .field("values", &format_args!("<redacted:{count}>"))
            .finish()
    }
}

impl SecretStore for MemorySecretStore {
    fn put(&self, account: &str, value: &SecretString) -> Result<(), SecretStoreError> {
        self.values
            .lock()
            .map_err(|_| SecretStoreError::Unavailable)?
            .insert(account.to_owned(), value.expose_secret().to_owned());
        Ok(())
    }

    fn get(&self, account: &str) -> Result<Option<SecretString>, SecretStoreError> {
        Ok(self
            .values
            .lock()
            .map_err(|_| SecretStoreError::Unavailable)?
            .get(account)
            .map(|value| SecretString::from(value.clone())))
    }

    fn delete(&self, account: &str) -> Result<(), SecretStoreError> {
        self.values
            .lock()
            .map_err(|_| SecretStoreError::Unavailable)?
            .remove(account);
        Ok(())
    }
}

#[derive(Default)]
pub struct MacKeychainStore;

impl fmt::Debug for MacKeychainStore {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter
            .debug_struct("MacKeychainStore")
            .field("service", &SERVICE)
            .finish()
    }
}

impl SecretStore for MacKeychainStore {
    fn put(&self, account: &str, value: &SecretString) -> Result<(), SecretStoreError> {
        SecKeychain::default()
            .and_then(|keychain| {
                keychain.set_generic_password(SERVICE, account, value.expose_secret().as_bytes())
            })
            .map_err(|_| SecretStoreError::Unavailable)
    }

    fn get(&self, account: &str) -> Result<Option<SecretString>, SecretStoreError> {
        let keychain = SecKeychain::default().map_err(|_| SecretStoreError::Unavailable)?;
        match keychain.find_generic_password(SERVICE, account) {
            Ok((value, _)) => String::from_utf8(value.as_ref().to_vec())
                .map(SecretString::from)
                .map(Some)
                .map_err(|_| SecretStoreError::Unavailable),
            Err(error) if error.code() == ITEM_NOT_FOUND => Ok(None),
            Err(_) => Err(SecretStoreError::Unavailable),
        }
    }

    fn delete(&self, account: &str) -> Result<(), SecretStoreError> {
        let keychain = SecKeychain::default().map_err(|_| SecretStoreError::Unavailable)?;
        match keychain.find_generic_password(SERVICE, account) {
            Ok((_, item)) => {
                item.delete();
                Ok(())
            }
            Err(error) if error.code() == ITEM_NOT_FOUND => Ok(()),
            Err(_) => Err(SecretStoreError::Unavailable),
        }
    }
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct SecretReceipt {
    pub present: bool,
    pub suffix: Option<String>,
    pub core_restarted: bool,
}

impl SecretReceipt {
    pub fn restarted(mut self) -> Self {
        self.core_restarted = true;
        self
    }
}

fn secret_spec(provider_id: &str, field: &str) -> Result<&'static str, SecretStoreError> {
    SECRET_SPECS
        .iter()
        .find(|(provider, name, _)| *provider == provider_id && *name == field)
        .map(|(_, _, launch_name)| *launch_name)
        .ok_or(SecretStoreError::InvalidTarget)
}

pub fn account_name(provider_id: &str, field: &str) -> Result<String, SecretStoreError> {
    secret_spec(provider_id, field)?;
    Ok(format!("{provider_id}.{field}"))
}

fn suffix(value: &str) -> Result<String, SecretStoreError> {
    let characters = value.chars().collect::<Vec<_>>();
    if characters.len() < 4 {
        return Err(SecretStoreError::InvalidValue);
    }
    let result = characters[characters.len() - 4..]
        .iter()
        .collect::<String>();
    if result.chars().any(char::is_whitespace) || result.chars().any(char::is_control) {
        return Err(SecretStoreError::InvalidValue);
    }
    Ok(result)
}

pub fn save_secret(
    store: &dyn SecretStore,
    provider_id: &str,
    field: &str,
    value: SecretString,
) -> Result<SecretReceipt, SecretStoreError> {
    let account = account_name(provider_id, field)?;
    let raw = value.expose_secret();
    if raw.trim().is_empty() || raw.len() > MAX_SECRET_BYTES {
        return Err(SecretStoreError::InvalidValue);
    }
    let receipt = SecretReceipt {
        present: true,
        suffix: Some(suffix(raw)?),
        core_restarted: false,
    };
    store.put(&account, &value)?;
    Ok(receipt)
}

pub fn delete_secret(
    store: &dyn SecretStore,
    provider_id: &str,
    field: &str,
) -> Result<SecretReceipt, SecretStoreError> {
    store.delete(&account_name(provider_id, field)?)?;
    Ok(SecretReceipt {
        present: false,
        suffix: None,
        core_restarted: false,
    })
}

pub fn load_launch_secrets(
    store: &dyn SecretStore,
) -> Result<BTreeMap<String, SecretString>, SecretStoreError> {
    let mut values = BTreeMap::new();
    for (provider_id, field, launch_name) in SECRET_SPECS {
        if let Some(value) = store.get(&account_name(provider_id, field)?)? {
            values.insert((*launch_name).to_owned(), value);
        }
    }
    Ok(values)
}

pub fn restore_secret(
    store: &dyn SecretStore,
    provider_id: &str,
    field: &str,
    previous: Option<&SecretString>,
) -> Result<(), SecretStoreError> {
    let account = account_name(provider_id, field)?;
    match previous {
        Some(value) => store.put(&account, value),
        None => store.delete(&account),
    }
}
