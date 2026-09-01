use northstar_desktop_lib::{
    lifecycle::{CloseAction, LifecycleState, TrayState, tray_state},
    sidecar::{CoreHealth, CoreState},
};

#[test]
fn close_hides_until_an_explicit_idempotent_quit() {
    let lifecycle = LifecycleState::default();
    assert_eq!(lifecycle.close_action(), CloseAction::Hide);
    assert!(lifecycle.begin_quit());
    assert!(!lifecycle.begin_quit());
    assert!(lifecycle.is_quitting());
    assert_eq!(lifecycle.close_action(), CloseAction::Allow);
}

#[test]
fn tray_state_depends_only_on_structured_core_health() {
    assert_eq!(
        tray_state(&CoreHealth {
            state: CoreState::Ready,
            pid: Some(42),
            generation: 1,
            safe_error_code: None,
        }),
        TrayState::Ready
    );
    assert_eq!(
        tray_state(&CoreHealth {
            state: CoreState::Blocked,
            pid: None,
            generation: 2,
            safe_error_code: Some("core_failed".into()),
        }),
        TrayState::Blocked
    );
}
