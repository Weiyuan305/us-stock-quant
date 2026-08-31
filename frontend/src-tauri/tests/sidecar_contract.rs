use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{Arc, Mutex},
};

use northstar_desktop_lib::sidecar::{
    CoreLaunchRequest, HealthProbe, ManagedChild, ProcessSpawner, SidecarError, SidecarSupervisor,
    SpawnRequest,
};
use secrecy::{ExposeSecret, SecretString};

#[derive(Default)]
struct Capture {
    spawn: Option<SpawnRequest>,
    stdin: String,
    stopped: usize,
}

struct FakeChild {
    capture: Arc<Mutex<Capture>>,
}

impl ManagedChild for FakeChild {
    fn pid(&self) -> u32 {
        4711
    }

    fn write_stdin(&mut self, value: &str) -> Result<(), SidecarError> {
        self.capture.lock().unwrap().stdin.push_str(value);
        Ok(())
    }

    fn read_readiness(&mut self, _maximum: usize) -> Result<String, SidecarError> {
        Ok(r#"{"event":"ready","pid":4711,"port":43117}"#.to_owned())
    }

    fn stop(&mut self) -> Result<(), SidecarError> {
        self.capture.lock().unwrap().stopped += 1;
        Ok(())
    }
}

struct FakeSpawner {
    capture: Arc<Mutex<Capture>>,
}

impl ProcessSpawner for FakeSpawner {
    fn spawn(&self, request: &SpawnRequest) -> Result<Box<dyn ManagedChild>, SidecarError> {
        self.capture.lock().unwrap().spawn = Some(request.clone());
        Ok(Box::new(FakeChild {
            capture: Arc::clone(&self.capture),
        }))
    }
}

#[derive(Default)]
struct FakeProbe {
    tokens: Mutex<Vec<String>>,
}

impl HealthProbe for FakeProbe {
    fn healthy(&self, base_url: &str, token: &SecretString) -> Result<bool, SidecarError> {
        assert_eq!(base_url, "http://127.0.0.1:43117");
        self.tokens
            .lock()
            .unwrap()
            .push(token.expose_secret().to_owned());
        Ok(true)
    }
}

#[test]
fn supervisor_delivers_secrets_only_through_stdin_and_returns_redacted_state() {
    let capture = Arc::new(Mutex::new(Capture::default()));
    let probe = Arc::new(FakeProbe::default());
    let mut supervisor = SidecarSupervisor::with_dependencies(
        Box::new(FakeSpawner {
            capture: Arc::clone(&capture),
        }),
        probe.clone(),
    );
    let marker = "never-print-sidecar-secret";
    let connection = supervisor
        .spawn_core(CoreLaunchRequest::new(
            PathBuf::from("/Applications/Northstar.app/Contents/MacOS/northstar-core"),
            PathBuf::from("/tmp/Northstar"),
            BTreeMap::from([("twelve_data_api_key".to_owned(), SecretString::from(marker))]),
            BTreeMap::new(),
        ))
        .unwrap();

    let captured = capture.lock().unwrap();
    let spawn = captured.spawn.as_ref().unwrap();
    assert_eq!(spawn.arguments, ["desktop-serve", "--launch-stdin"]);
    assert!(spawn.clear_environment);
    assert!(!format!("{spawn:?}").contains(marker));
    assert!(captured.stdin.contains(marker));
    let envelope: serde_json::Value = serde_json::from_str(captured.stdin.trim()).unwrap();
    let session_token = envelope["session_token"].as_str().unwrap();
    assert!(session_token.len() >= 43);
    assert!(!format!("{connection:?}").contains(session_token));
    assert!(!format!("{:?}", supervisor.health()).contains(session_token));
    assert!(!format!("{supervisor:?}").contains(session_token));
    assert!(!format!("{spawn:?}").contains(session_token));
    assert_eq!(probe.tokens.lock().unwrap().as_slice(), [session_token]);
}

#[test]
fn failed_replacement_keeps_the_existing_core_alive() {
    let capture = Arc::new(Mutex::new(Capture::default()));
    let mut supervisor = SidecarSupervisor::with_dependencies(
        Box::new(FakeSpawner {
            capture: Arc::clone(&capture),
        }),
        Arc::new(SequencedProbe {
            results: Mutex::new(vec![false, true]),
        }),
    );
    let request = || {
        CoreLaunchRequest::new(
            PathBuf::from("/tmp/northstar-core"),
            PathBuf::from("/tmp/Northstar"),
            BTreeMap::new(),
            BTreeMap::new(),
        )
    };
    let first = supervisor.spawn_core(request()).unwrap();

    assert!(supervisor.restart_core(request()).is_err());
    assert_eq!(supervisor.connection().unwrap(), first);
    assert_eq!(capture.lock().unwrap().stopped, 1);
}

struct SequencedProbe {
    results: Mutex<Vec<bool>>,
}

impl HealthProbe for SequencedProbe {
    fn healthy(&self, _base_url: &str, _token: &SecretString) -> Result<bool, SidecarError> {
        Ok(self.results.lock().unwrap().pop().unwrap())
    }
}
