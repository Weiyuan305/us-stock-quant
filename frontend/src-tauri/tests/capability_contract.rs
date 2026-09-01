use serde_json::Value;

#[test]
fn desktop_capability_allows_required_runtime_plugins_only() {
    let capability: Value =
        serde_json::from_str(include_str!("../capabilities/default.json")).unwrap();
    let permissions = capability["permissions"].as_array().unwrap();

    assert!(permissions.iter().any(|item| item == "core:default"));
    assert!(
        permissions
            .iter()
            .any(|item| item == "notification:allow-is-permission-granted")
    );
    assert!(
        !permissions
            .iter()
            .any(|item| item == "notification:default")
    );
    let opener = permissions
        .iter()
        .find(|item| item["identifier"] == "opener:allow-open-url")
        .expect("official URL opener capability");
    let allowed_urls = opener["allow"].as_array().expect("official URL allowlist");
    assert!(
        allowed_urls
            .iter()
            .any(|item| { item["url"] == "https://github.com/Weiyuan305/us-stock-quant/releases" })
    );
    assert!(allowed_urls.iter().all(|item| {
        item["url"]
            .as_str()
            .is_some_and(|url| url.starts_with("https://") && !url.contains('*'))
    }));
    assert!(!permissions.iter().any(|item| item == "opener:default"));
}
