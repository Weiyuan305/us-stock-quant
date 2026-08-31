use std::{env, fs, path::PathBuf};

const RELEASE_PAGE_URL: &str = "https://github.com/Weiyuan305/us-stock-quant/releases";

fn main() {
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("manifest directory"));
    let source = manifest_dir.join("../../build/desktop/build-info.json");
    let output = PathBuf::from(env::var("OUT_DIR").expect("build output directory"))
        .join("northstar-build-info.json");
    println!("cargo:rerun-if-changed={}", source.display());
    let contents = fs::read_to_string(&source).unwrap_or_else(|_| {
        format!(
            "{{\"built_at\":\"development\",\"commit\":\"{}\",\"release_page_url\":\"{}\",\"target\":\"aarch64-apple-darwin\",\"version\":\"{}\"}}",
            "0".repeat(40),
            RELEASE_PAGE_URL,
            env!("CARGO_PKG_VERSION")
        )
    });
    fs::write(output, contents).expect("write immutable Northstar build information");
    tauri_build::build()
}
