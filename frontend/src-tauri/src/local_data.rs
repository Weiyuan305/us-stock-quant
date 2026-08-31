use std::{
    fs,
    path::{Path, PathBuf},
};

use serde::Serialize;
use thiserror::Error;

pub const CONFIRMATION: &str = "DELETE NORTHSTAR DATA";

#[derive(Debug, Error, Clone, Copy, PartialEq, Eq)]
pub enum LocalDataError {
    #[error("local data confirmation is invalid")]
    ConfirmationInvalid,
    #[error("local data path is unsafe")]
    UnsafePath,
    #[error("local data deletion failed")]
    DeletionFailed,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct LocalDataReceipt {
    pub directories_removed: u8,
    pub keychain_items_removed: usize,
}

pub fn validated_roots(
    home: &Path,
    runtime: &Path,
    logs: &Path,
) -> Result<[PathBuf; 2], LocalDataError> {
    if !home.is_absolute() || home.parent().is_none() {
        return Err(LocalDataError::UnsafePath);
    }
    let expected_runtime = home.join("Library/Application Support/Northstar");
    let expected_logs = home.join("Library/Logs/Northstar");
    if runtime != expected_runtime || logs != expected_logs || runtime == home || logs == home {
        return Err(LocalDataError::UnsafePath);
    }
    for path in [runtime, logs] {
        if let Ok(metadata) = fs::symlink_metadata(path)
            && metadata.file_type().is_symlink()
        {
            return Err(LocalDataError::UnsafePath);
        }
    }
    Ok([runtime.to_path_buf(), logs.to_path_buf()])
}

pub fn delete_roots(
    confirmation: &str,
    home: &Path,
    runtime: &Path,
    logs: &Path,
) -> Result<u8, LocalDataError> {
    if confirmation != CONFIRMATION {
        return Err(LocalDataError::ConfirmationInvalid);
    }
    let roots = validated_roots(home, runtime, logs)?;
    let mut removed = 0_u8;
    for root in roots {
        if root.exists() {
            fs::remove_dir_all(&root).map_err(|_| LocalDataError::DeletionFailed)?;
            removed = removed.saturating_add(1);
        }
    }
    Ok(removed)
}
