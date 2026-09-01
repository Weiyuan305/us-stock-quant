use serde::{Deserialize, Serialize};

pub const RELEASE_PAGE_URL: &str = "https://github.com/Weiyuan305/us-stock-quant/releases";
const BUILD_INFO_JSON: &str = include_str!(concat!(env!("OUT_DIR"), "/northstar-build-info.json"));

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct BuildInfo {
    pub version: String,
    pub commit: String,
    pub built_at: String,
    pub target: String,
    pub release_page_url: String,
}

impl BuildInfo {
    fn parse(value: &str) -> Result<Self, ()> {
        let parsed: Self = serde_json::from_str(value).map_err(|_| ())?;
        let commit_is_valid = parsed.commit.len() == 40
            && parsed.commit.bytes().all(|value| value.is_ascii_hexdigit());
        if parsed.version.is_empty()
            || parsed.built_at.is_empty()
            || !commit_is_valid
            || parsed.target != "aarch64-apple-darwin"
            || parsed.release_page_url != RELEASE_PAGE_URL
        {
            return Err(());
        }
        Ok(parsed)
    }

    pub fn embedded() -> Result<Self, String> {
        Self::parse(BUILD_INFO_JSON).map_err(|_| "desktop_build_info_invalid".to_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::{BuildInfo, RELEASE_PAGE_URL};

    fn valid_json(url: &str) -> String {
        format!(
            "{{\"version\":\"0.2.0\",\"commit\":\"{}\",\"built_at\":\"2026-08-31T10:44:44+00:00\",\"target\":\"aarch64-apple-darwin\",\"release_page_url\":\"{url}\"}}",
            "a".repeat(40)
        )
    }

    #[test]
    fn embedded_build_info_is_valid_and_private_release_url_is_fixed() {
        let info = BuildInfo::embedded().expect("embedded build information");
        assert_eq!(info.release_page_url, RELEASE_PAGE_URL);
        assert_eq!(info.target, "aarch64-apple-darwin");
    }

    #[test]
    fn runtime_release_url_override_is_rejected() {
        assert!(BuildInfo::parse(&valid_json("https://example.com/releases")).is_err());
        assert!(BuildInfo::parse(&valid_json(RELEASE_PAGE_URL)).is_ok());
    }
}
