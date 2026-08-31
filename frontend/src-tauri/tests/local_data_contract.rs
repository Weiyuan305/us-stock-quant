#[path = "../src/local_data.rs"]
mod local_data;

use std::{fs, path::Path};

use local_data::{LocalDataError, LocalDataReceipt, delete_roots, validated_roots};

#[test]
fn deletion_requires_exact_confirmation_and_fixed_northstar_roots() {
    let temporary = tempfile::tempdir().unwrap();
    let home = temporary.path();
    let runtime = home.join("Library/Application Support/Northstar");
    let logs = home.join("Library/Logs/Northstar");
    fs::create_dir_all(&runtime).unwrap();
    fs::create_dir_all(&logs).unwrap();

    assert_eq!(
        delete_roots("", home, &runtime, &logs),
        Err(LocalDataError::ConfirmationInvalid)
    );
    assert!(validated_roots(home, Path::new("/"), &logs).is_err());
    assert!(validated_roots(home, home, &logs).is_err());
    assert_eq!(
        delete_roots("DELETE NORTHSTAR DATA", home, &runtime, &logs),
        Ok(2)
    );
    assert!(!runtime.exists());
    assert!(!logs.exists());
    assert_eq!(
        LocalDataReceipt {
            directories_removed: 2,
            keychain_items_removed: 0
        }
        .directories_removed,
        2
    );
}

#[cfg(unix)]
#[test]
fn deletion_refuses_a_symlinked_northstar_root() {
    use std::os::unix::fs::symlink;

    let temporary = tempfile::tempdir().unwrap();
    let home = temporary.path();
    let outside = temporary.path().join("outside");
    let runtime = home.join("Library/Application Support/Northstar");
    let logs = home.join("Library/Logs/Northstar");
    fs::create_dir_all(runtime.parent().unwrap()).unwrap();
    fs::create_dir_all(&outside).unwrap();
    fs::create_dir_all(&logs).unwrap();
    symlink(&outside, &runtime).unwrap();

    assert_eq!(
        delete_roots("DELETE NORTHSTAR DATA", home, &runtime, &logs),
        Err(LocalDataError::UnsafePath)
    );
    assert!(outside.exists());
}
