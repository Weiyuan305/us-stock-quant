use std::sync::atomic::{AtomicBool, Ordering};

use serde::Serialize;

use crate::sidecar::{CoreHealth, CoreState};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CloseAction {
    Hide,
    Allow,
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum TrayState {
    Ready,
    Attention,
    Blocked,
}

#[derive(Default)]
pub struct LifecycleState {
    quitting: AtomicBool,
}

impl LifecycleState {
    pub fn close_action(&self) -> CloseAction {
        if self.quitting.load(Ordering::Acquire) {
            CloseAction::Allow
        } else {
            CloseAction::Hide
        }
    }

    pub fn begin_quit(&self) -> bool {
        !self.quitting.swap(true, Ordering::AcqRel)
    }

    pub fn is_quitting(&self) -> bool {
        self.quitting.load(Ordering::Acquire)
    }
}

pub fn tray_state(health: &CoreHealth) -> TrayState {
    match health.state {
        CoreState::Ready if health.safe_error_code.is_none() => TrayState::Ready,
        CoreState::Ready => TrayState::Attention,
        CoreState::Starting => TrayState::Attention,
        CoreState::Blocked => TrayState::Blocked,
    }
}
