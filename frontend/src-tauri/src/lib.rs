mod preview;

pub fn run() {
    preview::run();
}

#[cfg(test)]
mod tests {
    use super::preview::{
        parse_preview_service_url, preview_service_url, should_restore_on_reopen,
    };

    #[test]
    fn preview_uses_only_the_fixed_loopback_live_service() {
        assert_eq!(preview_service_url().as_str(), "http://127.0.0.1:8000/");
        assert!(parse_preview_service_url("https://northstar.example").is_err());
        assert!(parse_preview_service_url("http://localhost:8000").is_err());
        assert!(parse_preview_service_url("http://127.0.0.1:8001").is_err());
        assert!(parse_preview_service_url("http://user:pass@127.0.0.1:8000").is_err());
    }

    #[test]
    fn macos_reopen_restores_only_when_all_windows_are_hidden() {
        assert!(should_restore_on_reopen(false));
        assert!(!should_restore_on_reopen(true));
    }
}
