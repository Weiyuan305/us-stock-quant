use northstar_desktop_lib::keychain::{
    MacKeychainStore, MemorySecretStore, SecretStore, account_name, delete_secret,
    load_launch_secrets, save_secret,
};
use secrecy::{ExposeSecret, SecretString};

#[test]
fn command_returns_only_presence_and_suffix() {
    let store = MemorySecretStore::default();
    let marker = "abcd-1234";
    let receipt =
        save_secret(&store, "twelve_data", "api_key", SecretString::from(marker)).unwrap();

    assert!(receipt.present);
    assert_eq!(receipt.suffix.as_deref(), Some("1234"));
    assert!(!receipt.core_restarted);
    assert!(!format!("{receipt:?}").contains(marker));
    assert_eq!(
        account_name("twelve_data", "api_key").unwrap(),
        "twelve_data.api_key"
    );
    assert_eq!(
        store
            .get("twelve_data.api_key")
            .unwrap()
            .unwrap()
            .expose_secret(),
        marker
    );
}

#[test]
fn allowlist_size_and_delete_contract_are_strict() {
    let store = MemorySecretStore::default();
    assert!(save_secret(&store, "unknown", "api_key", SecretString::from("abcd")).is_err());
    assert!(save_secret(&store, "twelve_data", "unknown", SecretString::from("abcd")).is_err());
    assert!(save_secret(&store, "twelve_data", "api_key", SecretString::from("   ")).is_err());
    assert!(
        save_secret(
            &store,
            "twelve_data",
            "api_key",
            SecretString::from("x".repeat(16_385))
        )
        .is_err()
    );

    save_secret(
        &store,
        "twelve_data",
        "api_key",
        SecretString::from("first-1111"),
    )
    .unwrap();
    save_secret(
        &store,
        "twelve_data",
        "api_key",
        SecretString::from("second-2222"),
    )
    .unwrap();
    assert_eq!(load_launch_secrets(&store).unwrap().len(), 1);

    let deleted = delete_secret(&store, "twelve_data", "api_key").unwrap();
    assert!(!deleted.present);
    assert_eq!(deleted.suffix, None);
    assert!(load_launch_secrets(&store).unwrap().is_empty());
    assert_eq!(
        delete_secret(&store, "twelve_data", "api_key").unwrap(),
        deleted
    );
}

#[test]
fn launch_secret_names_match_the_core_contract() {
    let store = MemorySecretStore::default();
    for (provider, field, expected) in [
        ("alpaca", "api_key_id", "alpaca_api_key"),
        ("alpaca", "secret_key", "alpaca_secret_key"),
        ("sec", "user_agent", "sec_user_agent"),
        ("marketaux", "api_token", "marketaux_api_token"),
        ("openai_compatible", "api_key", "news_ai_api_key"),
    ] {
        save_secret(
            &store,
            provider,
            field,
            SecretString::from(format!("{provider}-1234")),
        )
        .unwrap();
        assert!(load_launch_secrets(&store).unwrap().contains_key(expected));
    }
}

#[test]
#[ignore = "touches the signed-in user's macOS Keychain"]
fn macos_keychain_roundtrip_uses_a_random_disposable_account() {
    let store = MacKeychainStore;
    let account = format!(
        "integration.{}.{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    );
    let value = SecretString::from("northstar-keychain-test-4829");
    let _ = store.delete(&account);
    store.put(&account, &value).unwrap();
    assert_eq!(
        store.get(&account).unwrap().unwrap().expose_secret(),
        value.expose_secret()
    );
    store.delete(&account).unwrap();
    assert!(store.get(&account).unwrap().is_none());
}
