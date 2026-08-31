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
    assert!(permissions.iter().any(|item| {
        item["identifier"] == "opener:allow-open-url"
            && item["allow"]
                == serde_json::json!([
                    {"url": "https://github.com/Weiyuan305/us-stock-quant/releases"}
                ])
    }));
    assert!(!permissions.iter().any(|item| item == "opener:default"));
}
