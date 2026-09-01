# Northstar macOS Apple Silicon Desktop App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a private-distribution `Northstar.app` and `.dmg` for Apple Silicon Macs that runs the existing React product and Python 3.12 quant services without requiring a development environment, keeps each user's credentials in macOS Keychain, and continues verified real-data work from the menu bar after the main window closes.

**Architecture:** Tauri 2 owns the native window, tray, single-instance lifecycle, Keychain access, login startup, and supervision of two PyInstaller `onedir` sidecars. The always-on Core sidecar serves the existing typed FastAPI API on a random loopback port with a per-launch token; the Agent sidecar runs TradingAgents and AutoQuant only for explicitly requested work. SQLite and immutable Parquet stay authoritative in `~/Library/Application Support/Northstar`, while React remains a presentation client of the same `/api/v1` contracts.

**Tech Stack:** Tauri 2, Rust stable/aarch64-apple-darwin, React 19, TypeScript 7, Vite 8, Python 3.12, FastAPI, SQLAlchemy/Alembic, SQLite WAL, PyArrow/Parquet, PyInstaller `onedir`, macOS Security.framework Keychain, Vitest, Playwright, pytest, cargo test.

## Global Constraints

- Do not begin production sidecar, credential, migration, or distributable-release implementation until `codex/data-authority-layer` completes its real provider, 63-symbol bootstrap, ten-year publication, INTC trace, browser acceptance, and is merged into `us-stock/main`.
- A pre-merge local preview shell is allowed only when it connects to the fixed existing `http://127.0.0.1:8000` live service, loads no developer credentials, has no demo fallback, is labeled an internal preview, and is not presented as the self-contained distributable release.
- Rebase this branch onto the resulting `us-stock/main`; the expected schema parent is `20260828_0025`, and the first desktop migration is `20260831_0026`.
- Support only `aarch64-apple-darwin`; fail builds on Intel macOS, Rosetta, Windows, or Linux rather than publishing an untested artifact.
- Require macOS 13.0 or newer, bundle identifier `com.northstar.desktop`, and first desktop release version `0.2.0`.
- Both Core and Agent sidecars use Python `>=3.12,<3.13`.
- The production desktop UI is live-only; test fixtures may use isolated demo/e2e modes, but no user-facing production control can activate them.
- Never place provider or model secrets in SQLite, `.env`, process arguments, environment variables, logs, diagnostics, backups, build artifacts, Git, or API responses.
- SQLite stores only provider metadata, capability state, terms grants, Keychain item identity, and the final four characters needed for user recognition.
- Every user supplies and confirms their own provider/model credentials and official data-use terms.
- The app binds only to `127.0.0.1` on an OS-assigned port and rejects HTTP or WebSocket traffic without the current per-launch token.
- Closing the main window hides it; only “完全退出” terminates Core and the scheduler.
- AI and Agent work is manual by default and must not create background model charges.
- Provider failures must never fall back to demo data or generic “暂时无法完成” copy.
- No broker adapter, order table, execution API, or automatic trading behavior is in scope.
- All source edits use `apply_patch`; generated locks and formatter output may be produced by their owning tools.

---

## File and Boundary Map

The implementation creates these focused units:

- `backend/src/us_stock_quant/desktop/launch.py`: strict stdin launch envelope and secret-safe Core startup.
- `backend/src/us_stock_quant/desktop/session_auth.py`: per-launch HTTP/WebSocket authentication.
- `backend/src/us_stock_quant/desktop/paths.py`: macOS application data/log/backup path contract.
- `backend/src/us_stock_quant/desktop/backup.py`: pre-migration backup, manifest verification, retention, and restore.
- `backend/src/us_stock_quant/desktop/scheduler.py`: persistent bootstrap polling and wake-gap recovery.
- `backend/src/us_stock_quant/desktop/agent_entrypoint.py`: structured Agent sidecar stdin/stdout protocol.
- `backend/src/us_stock_quant/domain/provider_configuration.py`: provider identifiers, public registration links, credential-field metadata, and safe states.
- `backend/src/us_stock_quant/application/provider_configuration.py`: non-secret provider configuration and real capability-test orchestration.
- `backend/src/us_stock_quant/infrastructure/provider_configuration_repositories.py`: SQLite repository for non-secret configuration.
- `backend/alembic/versions/20260831_0026_desktop_provider_configuration.py`: provider configuration, desktop settings, and onboarding checkpoint tables.
- `backend/src/us_stock_quant/api/routes/desktop.py`: onboarding, desktop settings, task center, backup, and version endpoints.
- `backend/src/us_stock_quant/api/routes/provider_configuration.py`: registry, update, connection-test, and safe configuration endpoints.
- `frontend/src/desktop/runtime.ts`: web/desktop transport discovery without persisted session tokens.
- `frontend/src/desktop/keychain.ts`: typed Tauri command client for save/delete only; no read-secret method.
- `frontend/src/features/onboarding/*`: resumable four-step first-run flow.
- `frontend/src/features/settings/providers/*`: provider cards, official links, test results, and terms confirmation.
- `frontend/src/features/settings/tasks/*`: count-based bootstrap and scheduler task center.
- `frontend/src/features/settings/desktop/*`: login item, pause, backup, version, and diagnostic controls.
- `frontend/src-tauri/src/keychain.rs`: Security.framework implementation behind a testable trait.
- `frontend/src-tauri/src/sidecar.rs`: Core/Agent process supervision and secret-safe launch handshake.
- `frontend/src-tauri/src/tray.rs`: menu-bar state and commands.
- `frontend/src-tauri/src/lifecycle.rs`: single instance, close-to-tray, autostart, and clean quit.
- `frontend/src-tauri/src/build_info.rs`: immutable version/commit/release-page metadata.
- `packaging/northstar-core.spec` and `packaging/northstar-agent.spec`: PyInstaller `onedir` definitions.
- `scripts/build-macos-desktop.sh`: deterministic arm64 build, bundle inspection, ad-hoc signing, DMG, checksum, and manifest.
- `scripts/verify-macos-desktop.sh`: no-development-runtime bundle smoke and secret/architecture checks.
- `.github/workflows/macos-desktop.yml`: non-secret unit/build gate; real provider and second-Mac acceptance remain manual gates.

### Task 1: Establish the authenticated desktop Core entrypoint

**Files:**
- Create: `backend/src/us_stock_quant/desktop/__init__.py`
- Create: `backend/src/us_stock_quant/desktop/paths.py`
- Create: `backend/src/us_stock_quant/desktop/launch.py`
- Create: `backend/src/us_stock_quant/desktop/session_auth.py`
- Modify: `backend/src/us_stock_quant/api/app.py`
- Modify: `backend/src/us_stock_quant/cli.py`
- Test: `backend/tests/desktop/test_paths.py`
- Test: `backend/tests/desktop/test_launch.py`
- Test: `backend/tests/api/test_desktop_session_auth.py`
- Test: `backend/tests/scripts/test_cli_desktop_serve.py`

**Interfaces:**
- Consumes: existing `ProviderSettings`, `create_app`, CLI runtime option, and FastAPI route/websocket stack.
- Produces: `DesktopPaths.for_home(home: Path)`, `DesktopLaunchEnvelope.from_json_line(line: str)`, `create_desktop_app(envelope)`, and CLI command `desktop-serve --launch-stdin`.

- [ ] **Step 1: Write failing path and launch-envelope tests**

```python
def test_desktop_paths_are_rooted_in_the_mac_user_library(tmp_path: Path) -> None:
    paths = DesktopPaths.for_home(tmp_path)
    assert paths.runtime == tmp_path / "Library/Application Support/Northstar"
    assert paths.database == paths.runtime / "quant.sqlite3"
    assert paths.logs == tmp_path / "Library/Logs/Northstar"

def test_launch_envelope_rejects_unknown_and_blank_secret_fields() -> None:
    with pytest.raises(ValueError, match="desktop launch envelope is invalid"):
        DesktopLaunchEnvelope.from_json_line(
            '{"session_token":"x","runtime":"/tmp/n","secrets":{"twelve_data":""},"extra":1}'
        )
```

- [ ] **Step 2: Run the focused tests and confirm the red state**

Run: `backend/.venv/bin/python -m pytest backend/tests/desktop/test_paths.py backend/tests/desktop/test_launch.py -q`

Expected: collection fails because `us_stock_quant.desktop` does not exist.

- [ ] **Step 3: Implement strict paths and a secret-safe launch envelope**

```python
DesktopSecretName = Literal[
    "alpaca_api_key",
    "alpaca_secret_key",
    "twelve_data_api_key",
    "finnhub_api_key",
    "massive_api_key",
    "marketaux_api_token",
    "alpha_vantage_api_key",
    "news_ai_api_key",
    "agent_model_api_key",
]

@dataclass(frozen=True, slots=True)
class DesktopPaths:
    runtime: Path
    database: Path
    snapshots: Path
    reports: Path
    backups: Path
    logs: Path

    @classmethod
    def for_home(cls, home: Path) -> "DesktopPaths":
        root = home / "Library" / "Application Support" / "Northstar"
        return cls(root, root / "quant.sqlite3", root / "snapshots", root / "reports", root / "backups", home / "Library" / "Logs" / "Northstar")

class DesktopLaunchEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_token: SecretStr = Field(min_length=43, max_length=256)
    runtime: Path
    secrets: dict[DesktopSecretName, SecretStr]
    non_secret: dict[str, str | bool | int | float | None] = Field(default_factory=dict)
```

`DesktopLaunchEnvelope.__repr__` and validation errors must never include input values. `launch.py` reads exactly one bounded JSON line from stdin, converts the allowlisted names into `ProviderSettings`, clears the raw line, creates an already-bound `127.0.0.1:0` socket, writes one safe JSON readiness line containing only the port and process id, and serves Uvicorn with that socket.

- [ ] **Step 4: Write failing HTTP and WebSocket authentication tests**

```python
def test_desktop_http_requires_the_current_session_token(client_factory) -> None:
    client = client_factory(token="A" * 48)
    assert client.get("/api/v1/health").status_code == 401
    assert client.get("/api/v1/health", headers={"X-Northstar-Session": "A" * 48}).status_code == 200

def test_desktop_websocket_requires_token_subprotocol(app) -> None:
    with pytest.raises(WebSocketDisconnect) as rejected:
        with TestClient(app).websocket_connect("/api/v1/quotes/stream"):
            pass
    assert rejected.value.code == 4401
```

- [ ] **Step 5: Add `DesktopSessionAuthMiddleware` and app injection**

`create_app` gains `desktop_session_token: SecretStr | None` and `allowed_origins: tuple[str, ...] | None`. When a token is set, middleware uses `hmac.compare_digest`, accepts HTTP header `X-Northstar-Session`, accepts WebSocket subprotocols `northstar.v1` and `northstar.session.<base64url-token>`, returns safe `invalid_desktop_session`, and never logs the received value. Web-development `create_app()` without a token preserves the current behavior.

- [ ] **Step 6: Add and test `desktop-serve --launch-stdin`**

```python
desktop = commands.add_parser("desktop-serve", help="serve a private desktop session")
desktop.add_argument("--launch-stdin", action="store_true", required=True)
```

The CLI refuses terminal/argument secrets, reads the envelope from stdin, initializes directories with user-only permissions, and calls the pre-bound-socket server. The test launches it with a temporary home, reads the readiness line, calls `/api/v1/health` with and without the token, then terminates it.

- [ ] **Step 7: Run focused and regression tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/desktop backend/tests/api/test_desktop_session_auth.py backend/tests/scripts/test_cli_desktop_serve.py -q`

Expected: all pass, and captured stdout/stderr contains none of the test secret values.

- [ ] **Step 8: Commit Task 1**

```bash
git add backend/src/us_stock_quant/desktop backend/src/us_stock_quant/api/app.py backend/src/us_stock_quant/cli.py backend/tests/desktop backend/tests/api/test_desktop_session_auth.py backend/tests/scripts/test_cli_desktop_serve.py
git commit -m "feat: add authenticated desktop core runtime"
```

### Task 2: Create the Tauri shell and supervised Core sidecar

**Files:**
- Create: `frontend/src-tauri/Cargo.toml`
- Create: `frontend/src-tauri/build.rs`
- Create: `frontend/src-tauri/tauri.conf.json`
- Create: `frontend/src-tauri/capabilities/default.json`
- Create: `frontend/src-tauri/src/main.rs`
- Create: `frontend/src-tauri/src/lib.rs`
- Create: `frontend/src-tauri/src/sidecar.rs`
- Create: `frontend/src-tauri/src/state.rs`
- Create: `frontend/src-tauri/tests/sidecar_contract.rs`
- Modify: `frontend/package.json`
- Modify: `frontend/package-lock.json`

**Interfaces:**
- Consumes: `us-stock-quant desktop-serve --launch-stdin` and its one-line readiness protocol from Task 1.
- Produces: Tauri commands `runtime_connection() -> RuntimeConnection`, `restart_core() -> RuntimeConnection`, and `core_health() -> CoreHealth`; `SidecarSupervisor` owns one Core child and never exposes secrets.

- [ ] **Step 1: Scaffold Tauri dependencies and a failing supervisor contract test**

Use Tauri 2 packages only:

```toml
[dependencies]
tauri = { version = "2", features = ["tray-icon"] }
tauri-plugin-autostart = "2"
tauri-plugin-notification = "2"
tauri-plugin-opener = "2"
tauri-plugin-shell = "2"
tauri-plugin-single-instance = "2"
base64 = "0.22"
getrandom = "0.3"
reqwest = { version = "0.12", default-features = false, features = ["json", "rustls-tls"] }
serde = { version = "1", features = ["derive"] }
serde_json = "1"
secrecy = "0.10"
subtle = "2"
thiserror = "2"
tokio-tungstenite = { version = "0.28", features = ["rustls-tls-native-roots"] }
url = "2"
zeroize = "1"
```

Add renderer/build packages with `npm install @tauri-apps/api@^2 @tauri-apps/plugin-opener@^2 && npm install --save-dev @tauri-apps/cli@^2`; commit the resulting exact lockfile.

The first test uses a fixture executable that records its arguments and environment and implements the readiness protocol. It asserts the launch secret appears only in stdin, never in arguments, environment, returned connection metadata, debug output, or error text.

- [ ] **Step 2: Run cargo test and verify failure**

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml sidecar_contract -- --nocapture`

Expected: compilation fails because `SidecarSupervisor` is not implemented.

- [ ] **Step 3: Implement the supervisor and strict runtime connection**

```rust
#[derive(Clone, Serialize)]
pub struct RuntimeConnection {
    pub base_url: String,
    pub websocket_base_url: String,
    pub token_generation: u64,
}

#[derive(Clone, Serialize)]
pub struct CoreHealth {
    pub state: CoreState,
    pub pid: Option<u32>,
    pub generation: u64,
    pub safe_error_code: Option<String>,
}

pub struct SidecarSupervisor {
    child: Option<CommandChild>,
    session: Option<DesktopSession>,
    generation: u64,
}
```

`DesktopSession` stores the token in `SecretString` and implements a redacted `Debug`. `spawn_core` generates 32 random bytes with `getrandom`, base64url-encodes them, writes one JSON envelope to stdin, reads a readiness line capped at 4 KiB with a 20-second timeout, checks loopback/port/pid, probes authenticated `/api/v1/health`, and only then publishes `RuntimeConnection`. The frontend-visible command returns no token; a separate Tauri request proxy in Task 3 owns authenticated requests.

- [ ] **Step 4: Restrict Tauri capabilities and production content**

`tauri.conf.json` uses `frontend/dist`, a single main window initially hidden until Core is healthy, `macOS.minimumSystemVersion` matching the oldest tested Apple Silicon version, and CSP limited to bundled assets plus loopback connect sources. `capabilities/default.json` allows only the named bundled Core and Agent binaries and the exact opener/autostart/notification commands required by later tasks; arbitrary shell execution is forbidden.

- [ ] **Step 5: Make the tests pass and add frontend scripts**

```json
{
  "scripts": {
    "tauri": "tauri",
    "desktop:dev": "tauri dev",
    "desktop:build": "tauri build"
  }
}
```

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml`

Expected: all Rust tests pass and the fixture proves no secret appears outside stdin.

- [ ] **Step 6: Commit Task 2**

```bash
git add frontend/package.json frontend/package-lock.json frontend/src-tauri
git commit -m "feat: supervise the desktop core sidecar"
```

### Task 3: Route React HTTP and WebSocket traffic through the desktop session

**Files:**
- Create: `frontend/src/desktop/runtime.ts`
- Create: `frontend/src/desktop/runtime.test.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/api/quoteStream.ts`
- Modify: `frontend/src/api/quoteStream.test.ts`
- Modify: `frontend/src/app/ApiProvider.tsx`
- Modify: `frontend/src/main.tsx`
- Modify: `frontend/src/vite-env.d.ts`
- Modify: `frontend/src-tauri/src/lib.rs`
- Modify: `frontend/src-tauri/src/sidecar.rs`

**Interfaces:**
- Consumes: `SidecarSupervisor` and private in-process session from Task 2.
- Produces: `DesktopTransport.request(ApiRequest) -> ApiResponse`, `DesktopTransport.openQuoteStream()`, and browser-compatible `createRuntimeApiClient()`.

- [ ] **Step 1: Write failing transport tests**

```ts
it("uses Tauri IPC without exposing a desktop token to JavaScript", async () => {
  const invoke = vi.fn().mockResolvedValue({ status: 200, headers: {}, body: '{"status":"ok","service":"us-stock-quant","api_version":"v1"}' });
  const api = await createRuntimeApiClient({ isTauri: true, invoke });
  await api.health();
  expect(invoke).toHaveBeenCalledWith("api_request", expect.objectContaining({ path: "/api/v1/health" }));
  expect(JSON.stringify(invoke.mock.calls)).not.toContain("X-Northstar-Session");
});
```

Add a quote-stream test proving desktop quote events arrive through Tauri events while web development still uses the current browser WebSocket path.

- [ ] **Step 2: Run tests and verify the red state**

Run: `cd frontend && npm test -- --run src/desktop/runtime.test.ts src/api/client.test.ts src/api/quoteStream.test.ts`

Expected: failure because the desktop transport and Tauri commands do not exist.

- [ ] **Step 3: Implement a narrow Tauri API proxy**

Rust command contract:

```rust
#[derive(Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum HttpMethod { Get, Post, Put, Delete }

#[derive(Deserialize)]
struct ApiRequest { method: HttpMethod, path: String, body: Option<String> }

#[derive(Serialize)]
struct ApiResponse { status: u16, headers: BTreeMap<String, String>, body: String }
```

Only relative paths beginning `/api/v1/` are accepted; methods are `GET`, `POST`, `PUT`, and `DELETE`; request/response bodies are capped; redirects and arbitrary hosts are rejected. Rust inserts the session token and removes it from all errors. Quote WebSocket events are consumed in Rust with the authenticated subprotocol and re-emitted as validated `northstar://quote` events.

- [ ] **Step 4: Add `createRuntimeApiClient` while retaining web development**

`runtime.ts` detects `window.__TAURI_INTERNALS__`. Desktop uses `invoke`; normal browser tests and `npm run dev` keep relative `/api` requests. `ApiProvider` waits for runtime transport readiness and renders a bounded “正在启动本机核心” state rather than sending requests before Core is healthy.

- [ ] **Step 5: Run focused tests, typecheck, and browser regression tests**

Run: `cd frontend && npm test -- --run src/desktop/runtime.test.ts src/api/client.test.ts src/api/quoteStream.test.ts src/app/App.test.tsx`

Run: `cd frontend && npm run typecheck`

Expected: all pass; the desktop renderer has no API that returns the session token.

- [ ] **Step 6: Commit Task 3**

```bash
git add frontend/src/desktop frontend/src/api frontend/src/app/ApiProvider.tsx frontend/src/main.tsx frontend/src/vite-env.d.ts frontend/src-tauri/src/lib.rs frontend/src-tauri/src/sidecar.rs
git commit -m "feat: secure desktop API transport"
```

### Task 4: Persist non-secret provider configuration and onboarding checkpoints

**Files:**
- Create: `backend/src/us_stock_quant/domain/provider_configuration.py`
- Create: `backend/src/us_stock_quant/infrastructure/provider_configuration_repositories.py`
- Create: `backend/alembic/versions/20260831_0026_desktop_provider_configuration.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`
- Test: `backend/tests/domain/test_provider_configuration.py`
- Test: `backend/tests/infrastructure/test_provider_configuration_repositories.py`
- Test: `backend/tests/infrastructure/test_desktop_provider_configuration_migration.py`

**Interfaces:**
- Consumes: data-authority schema head `20260828_0025` and existing immutable grants/bootstrap records.
- Produces: `ProviderDefinition`, `ProviderConfiguration`, `OnboardingCheckpoint`, `DesktopSetting`, and repository CRUD that cannot accept secret values.

- [ ] **Step 1: Write failing domain tests for the allowlisted registry**

```python
def test_provider_registry_exposes_only_fixed_https_registration_urls() -> None:
    registry = provider_registry()
    assert registry["twelve_data"].registration_url == "https://twelvedata.com/register"
    assert all(item.registration_url.startswith("https://") for item in registry.values())

def test_provider_configuration_rejects_secret_fields() -> None:
    with pytest.raises(ValueError, match="secret fields are not persistable"):
        ProviderConfiguration.create("twelve_data", {"api_key": "secret"})
```

The registry includes current supported providers and model configuration, credential-field labels, official registration/help URLs, required capabilities, and whether each field is secret. Tests assert exact IDs and URLs so remote data cannot replace them.

- [ ] **Step 2: Run tests and verify failure**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_provider_configuration.py -q`

Expected: import failure for the new domain module.

- [ ] **Step 3: Implement the domain objects and secret-name denylist**

```python
ProviderId = Literal[
    "alpaca", "twelve_data", "finnhub", "massive", "sec", "marketaux",
    "alpha_vantage", "openai_compatible", "nasdaq_trader", "us_treasury",
    "wikimedia_sp500", "gdelt", "yahoo", "federal_reserve", "openfda",
]

PersistedValue = str | bool | int | float | None

@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    provider_id: ProviderId
    enabled: bool
    non_secret: Mapping[str, PersistedValue]
    secret_present: Mapping[str, bool]
    secret_suffix: Mapping[str, str | None]
    updated_at: datetime
```

Construction rejects keys matching the registry's secret fields and common secret/key/token/password patterns. Suffixes must be `None` or exactly four printable non-whitespace characters.

- [ ] **Step 4: Write and run failing migration/repository tests**

The migration test upgrades a fresh database from `20260828_0025` to `20260831_0026`, asserts `provider_configurations`, `desktop_settings`, and `onboarding_checkpoints`, verifies unique provider/setting keys, then runs schema audit. Repository tests prove a raw secret-like key cannot be inserted through the public API.

Run: `backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_provider_configuration_repositories.py backend/tests/infrastructure/test_desktop_provider_configuration_migration.py -q`

Expected: failure until the migration and repository exist.

- [ ] **Step 5: Implement migration, ORM, repository, and schema head**

The migration stores JSON only after deterministic validation. It does not copy `.env` or existing secret values. Existing provider configuration remains readable from `.env` for CLI/web development, but desktop startup supplies secrets only through the launch envelope.

- [ ] **Step 6: Run focused migration and schema tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/domain/test_provider_configuration.py backend/tests/infrastructure/test_provider_configuration_repositories.py backend/tests/infrastructure/test_desktop_provider_configuration_migration.py backend/tests/scripts/test_cli_db_upgrade.py -q`

Expected: all pass and fresh schema head equals `20260831_0026`.

- [ ] **Step 7: Commit Task 4**

```bash
git add backend/src/us_stock_quant/domain/provider_configuration.py backend/src/us_stock_quant/infrastructure/provider_configuration_repositories.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/schema_revision.py backend/alembic/versions/20260831_0026_desktop_provider_configuration.py backend/tests/domain/test_provider_configuration.py backend/tests/infrastructure/test_provider_configuration_repositories.py backend/tests/infrastructure/test_desktop_provider_configuration_migration.py
git commit -m "feat: persist desktop provider metadata"
```

### Task 5: Store provider secrets in macOS Keychain and restart Core safely

**Files:**
- Create: `frontend/src-tauri/src/keychain.rs`
- Create: `frontend/src-tauri/tests/keychain_contract.rs`
- Modify: `frontend/src-tauri/Cargo.toml`
- Modify: `frontend/src-tauri/src/lib.rs`
- Modify: `frontend/src-tauri/src/sidecar.rs`
- Create: `frontend/src/desktop/keychain.ts`
- Create: `frontend/src/desktop/keychain.test.ts`

**Interfaces:**
- Consumes: provider registry allowlist from Task 4, `SidecarSupervisor` from Task 2.
- Produces: Tauri commands `save_provider_secret(input) -> SecretReceipt` and `delete_provider_secret(input) -> SecretReceipt`; no command reads or returns secret content.

- [ ] **Step 1: Write failing Rust tests against an in-memory `SecretStore`**

```rust
#[test]
fn command_returns_only_presence_and_suffix() {
    let store = MemorySecretStore::default();
    let receipt = save_secret(&store, "twelve_data", "api_key", SecretString::from("abcd-1234"))?;
    assert!(receipt.present);
    assert_eq!(receipt.suffix.as_deref(), Some("1234"));
    assert!(!format!("{receipt:?}").contains("abcd"));
}
```

Tests cover allowlisted provider/field pairs, blank values, 16 KiB maximum, overwrite, delete, redacted errors, and deterministic Keychain account names.

- [ ] **Step 2: Run cargo test and confirm failure**

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml keychain_contract -- --nocapture`

Expected: failure because `SecretStore` and commands do not exist.

- [ ] **Step 3: Implement `SecretStore` with Security.framework**

```rust
trait SecretStore: Send + Sync {
    fn put(&self, account: &str, value: &SecretString) -> Result<(), SecretStoreError>;
    fn get(&self, account: &str) -> Result<Option<SecretString>, SecretStoreError>;
    fn delete(&self, account: &str) -> Result<(), SecretStoreError>;
}
```

Production uses `security-framework = "3"` generic passwords with service `com.northstar.desktop.provider`. Errors map to stable codes and never include the secret. Unit tests use `MemorySecretStore`; an opt-in macOS integration test uses a random account, verifies roundtrip, and deletes it in `Drop`/cleanup.

The command result is fixed and non-secret:

```rust
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct SecretReceipt {
    pub present: bool,
    pub suffix: Option<String>,
    pub core_restarted: bool,
}
```

- [ ] **Step 4: Make Core restart transactional**

On save/delete, Tauri first changes Keychain, constructs a new launch envelope from all allowlisted secrets, starts a replacement Core, waits for authenticated health, atomically swaps the active connection, and then stops the old Core. If replacement fails, Keychain is restored to its prior value and the old Core remains active. Only after success does the frontend persist the non-secret suffix through Task 6's API.

- [ ] **Step 5: Add and run TypeScript command-client tests**

```ts
await saveProviderSecret({ provider_id: "twelve_data", field: "api_key", value: "abcd-1234" });
expect(invoke).toHaveBeenCalledWith("save_provider_secret", expect.objectContaining({ value: "abcd-1234" }));
expect(result).toEqual({ present: true, suffix: "1234", core_restarted: true });
```

The module never stores the input in React state after submission and exposes no `readProviderSecret` function.

Run: `cd frontend && npm test -- --run src/desktop/keychain.test.ts && cargo test --manifest-path src-tauri/Cargo.toml`

Expected: all pass; secret scans of test output are empty.

- [ ] **Step 6: Commit Task 5**

```bash
git add frontend/src-tauri/Cargo.toml frontend/src-tauri/src/keychain.rs frontend/src-tauri/src/lib.rs frontend/src-tauri/src/sidecar.rs frontend/src-tauri/tests/keychain_contract.rs frontend/src/desktop/keychain.ts frontend/src/desktop/keychain.test.ts
git commit -m "feat: secure provider keys in macOS Keychain"
```

### Task 6: Expose provider registry, configuration, and real connection tests

**Files:**
- Create: `backend/src/us_stock_quant/application/provider_configuration.py`
- Create: `backend/src/us_stock_quant/api/routes/provider_configuration.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/provider_health.py`
- Test: `backend/tests/application/test_provider_configuration.py`
- Test: `backend/tests/api/test_provider_configuration_endpoints.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`

**Interfaces:**
- Consumes: registry/repository from Task 4, in-memory `ProviderSettings`, existing provider health, terms onboarding, and provider adapters.
- Produces: `GET /api/v1/provider-configurations`, `PUT /api/v1/provider-configurations/{id}`, and `POST /api/v1/provider-configurations/{id}/test` with strict safe contracts.

- [ ] **Step 1: Write failing backend API tests**

```python
def test_provider_configuration_never_returns_secret(client) -> None:
    response = client.get("/api/v1/provider-configurations")
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["registration_url"].startswith("https://")
    assert "api_key" not in json.dumps(body).lower()

def test_connection_test_reports_capability_not_just_http_success(client, alpaca_iex_only) -> None:
    response = client.post("/api/v1/provider-configurations/alpaca/test")
    assert response.json()["capabilities"]["sip_daily_bars"] == "unavailable"
    assert response.json()["capabilities"]["iex_quotes"] == "available"
```

- [ ] **Step 2: Run tests and verify failure**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_provider_configuration.py backend/tests/api/test_provider_configuration_endpoints.py -q`

Expected: 404/import failures.

- [ ] **Step 3: Implement safe configuration service and capability probes**

```python
class SafeQuotaRead(StrictApiModel):
    credits_used: int = Field(ge=0)
    credits_left: int | None = Field(default=None, ge=0)
    resets_at: datetime | None

class SafeProviderError(StrictApiModel):
    code: Literal[
        "credential_missing", "authentication_failed", "entitlement_missing",
        "rate_limited", "network_unavailable", "schema_changed", "internal_failure",
    ]
    retryable: bool
    retry_at: datetime | None

class ProviderConnectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider_id: ProviderId
    state: Literal["healthy", "degraded", "unavailable", "unconfigured"]
    capabilities: dict[str, Literal["available", "unavailable", "unknown"]]
    quota: SafeQuotaRead | None
    checked_at: datetime
    error: SafeProviderError | None
```

Each adapter probe uses the cheapest official request that proves the required capability, observes provider budgets, and maps authentication, entitlement, rate limit, network, schema, and internal errors. Raw responses, URLs with query secrets, and headers are not persisted.

- [ ] **Step 4: Add strict TypeScript decoders and client methods**

Reject unknown fields, non-HTTPS official links, unknown provider IDs, invalid capability states, negative quotas, and unsafe error codes. Tests assert an injected `api_key`, `token`, or `password` response field is rejected as `invalid_response`.

- [ ] **Step 5: Run focused backend and frontend tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_provider_configuration.py backend/tests/api/test_provider_configuration_endpoints.py backend/tests/api/test_provider_endpoints.py -q`

Run: `cd frontend && npm test -- --run src/api/client.test.ts`

Expected: all pass and response fixtures contain no secret values.

- [ ] **Step 6: Commit Task 6**

```bash
git add backend/src/us_stock_quant/application/provider_configuration.py backend/src/us_stock_quant/api/routes/provider_configuration.py backend/src/us_stock_quant/api/routes/__init__.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/provider_health.py backend/tests/application/test_provider_configuration.py backend/tests/api/test_provider_configuration_endpoints.py frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts
git commit -m "feat: configure and test desktop data sources"
```

### Task 7: Build the resumable first-run onboarding flow

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/desktop.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Test: `backend/tests/api/test_desktop_onboarding_endpoints.py`
- Create: `frontend/src/features/onboarding/OnboardingPage.tsx`
- Create: `frontend/src/features/onboarding/OnboardingPage.test.tsx`
- Create: `frontend/src/features/onboarding/onboardingModel.ts`
- Create: `frontend/src/features/onboarding/onboardingModel.test.ts`
- Create: `frontend/src/styles/onboarding.css`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Modify: `frontend/src/main.tsx`

**Interfaces:**
- Consumes: desktop settings/checkpoint repository, Task 5 secret commands, Task 6 provider APIs, existing personal-account configuration, and data-authority requirement/confirmation APIs.
- Produces: four-step route `/onboarding`, `GET/PUT /api/v1/desktop/onboarding`, and a completion gate that cannot be forged by the renderer.

- [ ] **Step 1: Write failing checkpoint API tests**

```python
def test_onboarding_cannot_complete_without_real_authority_and_provider_checks(client) -> None:
    response = client.put("/api/v1/desktop/onboarding", json={"requested_step": "complete"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "onboarding_incomplete"
```

The server derives completed steps from persisted account settings, provider configuration, live capability tests, seven current terms grants, and bootstrap state. It does not accept `completed=true` from the frontend.

- [ ] **Step 2: Implement the server-derived onboarding state**

```python
class SafeDesktopBlocker(StrictApiModel):
    code: Literal[
        "profile_missing", "credential_missing", "provider_unhealthy",
        "terms_missing", "terms_changed", "bootstrap_in_progress",
        "rate_limited", "critical_task_failed",
    ]
    provider_id: str | None
    requirement_id: str | None
    recovery_action: Literal[
        "complete_profile", "configure_provider", "test_provider",
        "confirm_terms", "wait_until_retry", "retry_task",
    ]

class DesktopOnboardingRead(StrictApiModel):
    current_step: Literal["profile", "providers", "terms", "bootstrap", "complete"]
    profile_ready: bool
    providers_ready: bool
    terms_ready: bool
    bootstrap_ready: bool
    blockers: list[SafeDesktopBlocker]
```

Persist only the last visited step and user preferences; readiness remains derived.

- [ ] **Step 3: Write failing React state-machine tests**

Tests cover first install, resume after relaunch, back navigation, provider registration via Tauri opener, secret save without redisplay, connection failure, terms checksum change, and bootstrap count progress. A successful UI click cannot advance if the next server state remains blocked.

Run: `cd frontend && npm test -- --run src/features/onboarding/onboardingModel.test.ts src/features/onboarding/OnboardingPage.test.tsx`

Expected: component/module missing failures.

- [ ] **Step 4: Implement the four-step UI**

Steps are exactly `本机资料`, `数据源`, `官方条款`, and `真实数据初始化`. Official links open through `tauri-plugin-opener`; web-development fallback uses `window.open` only for registry allowlisted HTTPS origins. Password inputs clear immediately after submit and display only `已保存 · ••••1234` from the safe receipt.

- [ ] **Step 5: Gate the main app on server onboarding state**

`main.tsx` creates the runtime client, fetches `/desktop/onboarding`, and renders `OnboardingPage` until `current_step === "complete"`. No `/today` data call occurs before the gate. Existing web development with an already initialized runtime continues directly to `App`.

- [ ] **Step 6: Run focused tests and typecheck**

Run: `backend/.venv/bin/python -m pytest backend/tests/api/test_desktop_onboarding_endpoints.py -q`

Run: `cd frontend && npm test -- --run src/features/onboarding src/app/App.test.tsx && npm run typecheck`

Expected: all pass and snapshots contain no demo-mode control or secret value.

- [ ] **Step 7: Commit Task 7**

```bash
git add backend/src/us_stock_quant/api/routes/desktop.py backend/src/us_stock_quant/api/routes/__init__.py backend/src/us_stock_quant/api/schemas.py backend/tests/api/test_desktop_onboarding_endpoints.py frontend/src/features/onboarding frontend/src/styles/onboarding.css frontend/src/app/App.tsx frontend/src/app/App.test.tsx frontend/src/main.tsx
git commit -m "feat: guide desktop first-run onboarding"
```

### Task 8: Turn the data-source panel into a complete settings center

**Files:**
- Create: `frontend/src/features/settings/SettingsPage.tsx`
- Create: `frontend/src/features/settings/SettingsPage.test.tsx`
- Create: `frontend/src/features/settings/providers/ProviderSettings.tsx`
- Create: `frontend/src/features/settings/providers/ProviderSettings.test.tsx`
- Create: `frontend/src/features/settings/providers/ProviderCard.tsx`
- Create: `frontend/src/features/settings/providers/providerCopy.ts`
- Create: `frontend/src/styles/settings.css`
- Modify: `frontend/src/components/ProviderHealthPanel.tsx`
- Modify: `frontend/src/components/ProviderHealthPanel.test.tsx`
- Modify: `frontend/src/features/more/MorePage.tsx`
- Modify: `frontend/src/app/App.tsx`

**Interfaces:**
- Consumes: provider registry/config/test APIs, Keychain commands, existing data-authority APIs, and safe provider health.
- Produces: route `/settings/providers`, non-secret provider cards, and a compact health panel linking to configuration.

- [ ] **Step 1: Write failing user-flow tests**

```tsx
it("registers, saves, restarts, tests, and masks a Twelve Data key", async () => {
  render(<ProviderSettings api={api} keychain={keychain} />);
  await user.click(screen.getByRole("link", { name: /注册 Twelve Data/ }));
  await user.type(screen.getByLabelText("API Key"), "test-secret-1234");
  await user.click(screen.getByRole("button", { name: "保存并测试" }));
  expect(keychain.save).toHaveBeenCalled();
  expect(await screen.findByText("已保存 · ••••1234")).toBeVisible();
  expect(screen.queryByDisplayValue("test-secret-1234")).not.toBeInTheDocument();
});
```

Additional tests cover delete, unconfigured sources, IEX/SIP capability split, daily quota retry time, terms refresh/change, optional model configuration, and error-specific recovery actions.

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- --run src/features/settings/providers/ProviderSettings.test.tsx src/components/ProviderHealthPanel.test.tsx`

Expected: missing settings components/routes.

- [ ] **Step 3: Implement the settings route and cards**

Each card renders purpose, criticality, registration link, configured suffix, capability list, quota, last success, test button, terms state, and a safe error action. The compact header panel remains read-only and links to the full settings page; it does not accept secrets in a modal.

- [ ] **Step 4: Make production live-only explicit**

Remove any production desktop mode selector. Test and web development may still inject `DataMode.DEMO`, but the desktop runtime client rejects request paths containing `mode=demo` and the UI never emits them.

- [ ] **Step 5: Run frontend tests, typecheck, and build**

Run: `cd frontend && npm test -- --run src/features/settings src/components/ProviderHealthPanel.test.tsx src/features/more/MorePage.test.tsx src/app/App.test.tsx`

Run: `cd frontend && npm run typecheck && npm run build`

Expected: all pass; production output contains `真实数据` and no user-facing `演示模式` control.

- [ ] **Step 6: Commit Task 8**

```bash
git add frontend/src/features/settings frontend/src/styles/settings.css frontend/src/components/ProviderHealthPanel.tsx frontend/src/components/ProviderHealthPanel.test.tsx frontend/src/features/more/MorePage.tsx frontend/src/app/App.tsx
git commit -m "feat: add desktop data source settings"
```

### Task 9: Run persistent bootstrap and background jobs with count-based progress

**Files:**
- Create: `backend/src/us_stock_quant/desktop/scheduler.py`
- Create: `backend/tests/desktop/test_scheduler.py`
- Modify: `backend/src/us_stock_quant/api/routes/desktop.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Test: `backend/tests/api/test_desktop_task_endpoints.py`
- Create: `frontend/src/features/settings/tasks/TaskCenter.tsx`
- Create: `frontend/src/features/settings/tasks/TaskCenter.test.tsx`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`

**Interfaces:**
- Consumes: `DataBootstrapService.run_once(limit)`, `BootstrapProgress`, news schedule, live publication service, and persisted run records from the merged data-authority branch.
- Produces: `DesktopScheduler.tick(now)`, `GET /api/v1/desktop/tasks`, `POST /api/v1/desktop/tasks/refresh`, and `PUT /api/v1/desktop/tasks/pause`.

- [ ] **Step 1: Write failing deterministic scheduler tests**

```python
async def test_scheduler_resumes_due_bootstrap_after_wake(fake_clock, bootstrap) -> None:
    scheduler = DesktopScheduler(bootstrap=bootstrap, clock=fake_clock)
    await scheduler.tick()
    fake_clock.advance(hours=9)
    await scheduler.tick()
    assert bootstrap.run_limits == [8, 8]

async def test_daily_quota_wait_does_not_busy_loop(fake_clock, bootstrap) -> None:
    bootstrap.progress_value = progress(next_retry_at=datetime(2026, 9, 1, tzinfo=UTC))
    await scheduler.tick()
    await scheduler.tick()
    assert bootstrap.calls == 0
```

Tests also cover pause, resume, Core restart, market holiday, missing authority, provider 429, and no duplicate task enqueue.

- [ ] **Step 2: Implement bounded scheduler ticks**

The scheduler never sleeps in provider code. It polls persisted next-due times on a short heartbeat, runs at most one bounded batch per tick, and recomputes due work after a detected monotonic-clock gap. News and live publication use their existing idempotency keys. AI/Agent services are absent from automatic jobs.

- [ ] **Step 3: Write failing task-center API/UI tests**

The API returns exact totals, completed/failed/rate-limited counts, current symbol, next retry, active operation, paused state, and safe blockers. The React test asserts `18/63` and the real retry timestamp; it forbids arbitrary percentage fields.

- [ ] **Step 4: Implement task endpoints and UI**

```python
class DesktopTaskSummary(StrictApiModel):
    total: int = Field(ge=0)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    rate_limited: int = Field(ge=0)
    current_symbol: str | None
    next_retry_at: datetime | None
    paused: bool
    blockers: list[SafeDesktopBlocker]
```

The “立即刷新” endpoint enqueues due work but still respects provider budgets; it cannot reset retry times or credit ledgers.

- [ ] **Step 5: Run focused backend/frontend tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/desktop/test_scheduler.py backend/tests/api/test_desktop_task_endpoints.py backend/tests/application/test_data_bootstrap.py -q`

Run: `cd frontend && npm test -- --run src/features/settings/tasks/TaskCenter.test.tsx src/api/client.test.ts`

Expected: all pass; no progress can remain at an invented `10%`.

- [ ] **Step 6: Commit Task 9**

```bash
git add backend/src/us_stock_quant/desktop/scheduler.py backend/src/us_stock_quant/api/routes/desktop.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/application/container.py backend/tests/desktop/test_scheduler.py backend/tests/api/test_desktop_task_endpoints.py frontend/src/features/settings/tasks frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts
git commit -m "feat: schedule durable desktop data tasks"
```

### Task 10: Implement menu-bar lifecycle, login startup, and notifications

**Files:**
- Create: `frontend/src-tauri/src/tray.rs`
- Create: `frontend/src-tauri/src/lifecycle.rs`
- Create: `frontend/src-tauri/tests/lifecycle_contract.rs`
- Modify: `frontend/src-tauri/src/lib.rs`
- Modify: `frontend/src-tauri/src/state.rs`
- Modify: `frontend/src-tauri/tauri.conf.json`
- Create: `frontend/src/features/settings/desktop/DesktopSettings.tsx`
- Create: `frontend/src/features/settings/desktop/DesktopSettings.test.tsx`
- Modify: `frontend/src/features/settings/SettingsPage.tsx`

**Interfaces:**
- Consumes: Core/task health, Tauri autostart/notification/single-instance plugins, and Task 9 pause/refresh endpoints.
- Produces: tray states `ready`, `attention`, `blocked`; commands `show_main_window`, `refresh_now`, `set_paused`, `show_logs`, and `quit_northstar`.

- [ ] **Step 1: Write failing Rust lifecycle tests**

Tests inject fake windows, supervisor, scheduler client, and autostart backend. They assert close hides instead of exits; second instance focuses the main window; quit waits for Core shutdown and leaves no child; repeated quit is idempotent; tray status maps only from structured Core states.

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml lifecycle_contract -- --nocapture`

Expected: compile failure until lifecycle modules exist.

- [ ] **Step 2: Implement close-to-tray and single-instance behavior**

`WindowEvent::CloseRequested` calls `prevent_close()` and hides the window unless an atomic `quitting` flag is set. The single-instance callback shows/focuses the existing window and discards incoming arguments. “完全退出” sets `quitting`, pauses scheduling, requests graceful Core termination, waits up to 15 seconds, kills only the owned child if necessary, then exits.

- [ ] **Step 3: Implement tray and autostart**

Tray items use the exact Chinese labels from the design. Login startup defaults on only after onboarding completes; the user can disable it. No privileged helper or administrator access is requested.

- [ ] **Step 4: Add notification deduplication and UI settings tests**

Only `decision_ready`, `credential_action_required`, `terms_action_required`, and `critical_failure_after_retries` can notify. A persisted dedupe key prevents repeated notifications for the same event. React tests cover toggle failure rollback and show the actual login-item state returned by Tauri.

- [ ] **Step 5: Run Rust and frontend tests**

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml && npm test -- --run src/features/settings/desktop/DesktopSettings.test.tsx`

Expected: all pass and quitting leaves no fixture child process.

- [ ] **Step 6: Commit Task 10**

```bash
git add frontend/src-tauri/src/tray.rs frontend/src-tauri/src/lifecycle.rs frontend/src-tauri/src/lib.rs frontend/src-tauri/src/state.rs frontend/src-tauri/tauri.conf.json frontend/src-tauri/tests/lifecycle_contract.rs frontend/src/features/settings/desktop frontend/src/features/settings/SettingsPage.tsx
git commit -m "feat: keep Northstar active in the menu bar"
```

### Task 11: Isolate TradingAgents and AutoQuant in the Agent sidecar

**Files:**
- Create: `backend/src/us_stock_quant/desktop/agent_entrypoint.py`
- Create: `backend/src/us_stock_quant/application/desktop_agent_launcher.py`
- Test: `backend/tests/desktop/test_agent_entrypoint.py`
- Test: `backend/tests/application/test_desktop_agent_launcher.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/ai_research.py`
- Modify: `backend/src/us_stock_quant/application/quant_research_adapters.py`
- Modify: `frontend/src-tauri/src/sidecar.rs`
- Modify: `frontend/src-tauri/capabilities/default.json`

**Interfaces:**
- Consumes: existing TradingAgents/AutoQuant services, Core-owned run records, user model secrets held by Tauri, and a bundled `northstar-agent` executable.
- Produces: newline-delimited `AgentRequest`/`AgentEvent` protocol, `DesktopAgentLauncher.submit(request)`, and agent `--self-test`.

- [ ] **Step 1: Write failing protocol tests**

```python
def test_agent_entrypoint_rejects_unknown_operations_without_echoing_input() -> None:
    result = run_agent_line('{"operation":"shell","api_key":"never-print"}')
    assert result == {"event": "failed", "code": "invalid_agent_request", "retryable": False}
    assert "never-print" not in captured_output()
```

Tests cover AI single-stock, AutoQuant campaign, cancellation, timeout, malformed model output, crash recovery, and stdout events that never contain prompt bodies, credentials, balances, or raw provider inputs.

- [ ] **Step 2: Implement strict Agent protocol and self-test**

```python
class AgentRequest(StrictModel):
    request_id: str
    operation: Literal["ai_single_stock", "autoquant_campaign", "self_test"]
    artifact_request_path: Path
    result_path: Path

class AgentEvent(StrictModel):
    request_id: str
    event: Literal["accepted", "progress", "completed", "failed"]
    completed_steps: int | None = Field(default=None, ge=0)
    total_steps: int | None = Field(default=None, ge=1)
    current_node: str | None = None
    artifact_path: Path | None = None
    error_code: Literal[
        "invalid_agent_request", "model_authentication", "model_rate_limited",
        "model_output_invalid", "agent_timeout", "agent_failed",
    ] | None = None
```

Large research inputs remain local artifacts referenced by bounded paths under the runtime root; they are not placed on arguments, environment, or stdout. Model credentials are delivered through the same Tauri-to-stdin secret channel and held only in Agent memory.

- [ ] **Step 3: Implement Core launcher and failure isolation**

Core persists the run before asking Tauri to start Agent. Agent appends structured progress; Core validates and imports the final artifact atomically. Agent exit/timeout marks only that run failed. Core never exits and no deterministic factor/decision table is mutated by an incomplete Agent result.

- [ ] **Step 4: Run focused tests and existing AI/research regressions**

Run: `backend/.venv/bin/python -m pytest backend/tests/desktop/test_agent_entrypoint.py backend/tests/application/test_desktop_agent_launcher.py backend/tests/application/test_ai_research.py backend/tests/application/test_quant_research.py -q`

Expected: all pass, including forced Agent process termination.

- [ ] **Step 5: Commit Task 11**

```bash
git add backend/src/us_stock_quant/desktop/agent_entrypoint.py backend/src/us_stock_quant/application/desktop_agent_launcher.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/ai_research.py backend/src/us_stock_quant/application/quant_research_adapters.py backend/tests/desktop/test_agent_entrypoint.py backend/tests/application/test_desktop_agent_launcher.py frontend/src-tauri/src/sidecar.rs frontend/src-tauri/capabilities/default.json
git commit -m "feat: isolate desktop agent research"
```

### Task 12: Add backup, migration rollback, logs, and safe diagnostics

**Files:**
- Create: `backend/src/us_stock_quant/desktop/backup.py`
- Create: `backend/src/us_stock_quant/desktop/diagnostics.py`
- Create: `frontend/src-tauri/src/local_data.rs`
- Create: `frontend/src-tauri/tests/local_data_contract.rs`
- Test: `backend/tests/desktop/test_backup.py`
- Test: `backend/tests/desktop/test_diagnostics.py`
- Modify: `backend/src/us_stock_quant/desktop/launch.py`
- Modify: `backend/src/us_stock_quant/api/routes/desktop.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Create: `frontend/src/features/settings/desktop/BackupSettings.tsx`
- Create: `frontend/src/features/settings/desktop/BackupSettings.test.tsx`

**Interfaces:**
- Consumes: Application Support paths, Alembic/schema audit, SQLite online backup API, immutable snapshot files, and existing secret scanner patterns.
- Produces: `BackupService.create_pre_migration()`, `verify(manifest)`, `restore(backup_id)`, `prune(keep=7)`, `DiagnosticExporter.export_safe()`, and a Tauri-owned destructive `delete_all_local_data` flow that operates only on resolved Northstar paths.

- [ ] **Step 1: Write failing backup atomicity tests**

```python
def test_failed_migration_restores_the_verified_backup(tmp_path: Path) -> None:
    service = BackupService(paths(tmp_path))
    original = seeded_database(tmp_path)
    with pytest.raises(MigrationFailed):
        service.migrate_or_restore(lambda _: (_ for _ in ()).throw(RuntimeError("boom")))
    assert sha256_file(original) == sha256_file(paths(tmp_path).database)
```

Tests cover WAL checkpoint/online backup, manifest hashes, corrupt backup rejection, insufficient disk, seven-backup retention, and restore to a staging path followed by atomic replace.

- [ ] **Step 2: Implement backup and launch integration**

Core startup creates a backup only when the schema revision will change. It verifies the backup, runs migration, runs schema audit, and then prunes. Failure restores and re-audits the prior database before returning `desktop_migration_failed`.

- [ ] **Step 3: Write failing diagnostic-redaction tests**

Seed SQLite, logs, exception messages, environment fixtures, and filenames with known fake provider/model secrets, balances, and request payloads. Assert the archive contains none of them and does contain build version, schema revision, provider-safe states, task counts, and diagnostic id.

- [ ] **Step 4: Implement structured rotating logs and diagnostic export**

Use size-bounded rotating JSON logs under `~/Library/Logs/Northstar`. The exporter uses an allowlist, never copies the database, snapshots, reports, `.env`, Keychain data, or Agent prompt artifacts, and runs a final exact-secret plus pattern scan before publishing the archive.

- [ ] **Step 5: Write and implement the explicit local-data deletion contract**

Rust tests use a temporary fake home and assert that deletion refuses `/`, `$HOME`, symlinks escaping the Northstar roots, blank confirmations, and an active Core process. The only accepted confirmation is the exact string `DELETE NORTHSTAR DATA`. After confirmation, Tauri fully stops owned sidecars, removes only the resolved Application Support and Northstar log directories, deletes only allowlisted `com.northstar.desktop.provider` Keychain accounts, and returns a deletion receipt with counts but no deleted values. It never follows directory symlinks and never accepts a caller-provided filesystem path.

- [ ] **Step 6: Run focused and migration regression tests**

Run: `backend/.venv/bin/python -m pytest backend/tests/desktop/test_backup.py backend/tests/desktop/test_diagnostics.py backend/tests/infrastructure backend/tests/scripts/test_cli_db_upgrade.py -q`

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml local_data_contract -- --nocapture && npm test -- --run src/features/settings/desktop/BackupSettings.test.tsx`

Expected: all pass; injected migration failure leaves the original database readable.

- [ ] **Step 7: Commit Task 12**

```bash
git add backend/src/us_stock_quant/desktop/backup.py backend/src/us_stock_quant/desktop/diagnostics.py backend/src/us_stock_quant/desktop/launch.py backend/src/us_stock_quant/api/routes/desktop.py backend/src/us_stock_quant/api/schemas.py backend/tests/desktop/test_backup.py backend/tests/desktop/test_diagnostics.py frontend/src-tauri/src/local_data.rs frontend/src-tauri/tests/local_data_contract.rs frontend/src/features/settings/desktop/BackupSettings.tsx frontend/src/features/settings/desktop/BackupSettings.test.tsx
git commit -m "feat: protect desktop data and diagnostics"
```

### Task 13: Build reproducible PyInstaller sidecars and the private DMG

**Files:**
- Create: `packaging/northstar-core.spec`
- Create: `packaging/northstar-agent.spec`
- Create: `packaging/desktop-hooks/hook-us_stock_quant.py`
- Create: `packaging/desktop-hooks/hook-tradingagents.py`
- Create: `scripts/build-macos-desktop.sh`
- Create: `scripts/verify-macos-desktop.sh`
- Create: `scripts/generate-desktop-icons.sh`
- Create: `scripts/generate-build-info.py`
- Create: `backend/tests/scripts/test_generate_build_info.py`
- Create: `frontend/src-tauri/icons/.gitkeep`
- Modify: `backend/pyproject.toml`
- Modify: `frontend/src-tauri/tauri.conf.json`
- Modify: `frontend/src-tauri/Cargo.toml`
- Modify: `Makefile`
- Modify: `.gitignore`

**Interfaces:**
- Consumes: Core/Agent entrypoints, Tauri bundle, `frontend/public/favicon.svg`, exact Git commit, and installed Python 3.12/Rust/Node toolchains.
- Produces: `dist/Northstar-<version>-arm64.dmg`, `dist/Northstar-<version>-arm64.dmg.sha256`, and `dist/Northstar-<version>-manifest.json`.

- [ ] **Step 1: Write failing build-info tests**

```python
def test_build_info_is_reproducible_and_contains_no_dirty_guess(tmp_path: Path) -> None:
    info = generate(version="0.2.0", commit="a" * 40, dirty=False, release_url=RELEASE_URL)
    assert set(info) == {"version", "commit", "built_at", "target", "release_page_url"}
    assert info["target"] == "aarch64-apple-darwin"
```

The generator rejects dirty trees for release builds, non-40-character commits, non-HTTPS release URLs, and any environment-derived secrets.

- [ ] **Step 2: Implement PyInstaller `onedir` specs and import smoke**

Add `desktop = ["pyinstaller>=6.22,<7"]` to backend optional dependencies. Both specs use the repository packages, explicit data assets, and collected dynamic imports. They exclude tests, `.env`, runtime data, caches, Git metadata, and unrelated provider fixtures. Build first into `build/desktop/core` and `build/desktop/agent`; run each executable's `--self-test` before Tauri bundling.

- [ ] **Step 3: Generate real icons from the existing SVG**

`generate-desktop-icons.sh` renders the committed `frontend/public/favicon.svg` at all required iconset sizes using macOS tools, then creates `icon.icns`. Generated PNG/ICNS files remain build outputs; the source SVG stays authoritative.

- [ ] **Step 4: Implement the arm64-only build script**

The script uses `set -euo pipefail`, verifies `uname -m == arm64`, Python 3.12, clean Git, correct `us-stock` remote ancestry, Node/Rust versions, and no provider environment variables inherited into the build. It runs backend/frontend/Rust gates, builds both sidecars, assembles Tauri resources, runs `npm run desktop:build`, ad-hoc signs nested binaries then the `.app`, creates `.dmg`, and writes SHA-256/manifest.

No build command reads `.env`; real acceptance credentials are loaded only at runtime from the accepting user's Keychain.

- [ ] **Step 5: Implement bundle verification**

`verify-macos-desktop.sh` checks with `file`, `lipo`, `codesign`, `otool`, `spctl` informational output, archive listing, and the project secret scanner. It mounts the DMG in a temporary directory, launches the bundled Core `--self-test` and Agent `--self-test` with an empty temporary HOME, verifies no Python/Node lookup, checks no fixed port 8000 listener, then unmounts without deleting user paths.

- [ ] **Step 6: Run a candidate build locally**

Run: `make desktop-build`

Run: `make desktop-verify`

Expected: both pass and produce one arm64 DMG, matching checksum, manifest, `.app`, Core `onedir`, and Agent `onedir` with no secrets.

- [ ] **Step 7: Commit Task 13 without generated binaries**

```bash
git add packaging scripts/build-macos-desktop.sh scripts/verify-macos-desktop.sh scripts/generate-desktop-icons.sh scripts/generate-build-info.py backend/tests/scripts/test_generate_build_info.py backend/pyproject.toml frontend/src-tauri/icons/.gitkeep frontend/src-tauri/tauri.conf.json frontend/src-tauri/Cargo.toml Makefile .gitignore
git commit -m "build: package the Apple Silicon desktop app"
```

### Task 14: Add version, release-page, and final desktop settings UX

**Files:**
- Create: `frontend/src-tauri/src/build_info.rs`
- Modify: `frontend/src-tauri/src/lib.rs`
- Create: `frontend/src/features/settings/desktop/AboutNorthstar.tsx`
- Create: `frontend/src/features/settings/desktop/AboutNorthstar.test.tsx`
- Modify: `frontend/src/features/settings/SettingsPage.tsx`
- Modify: `frontend/src/styles/settings.css`
- Create: `docs/desktop-installation.md`
- Create: `docs/desktop-privacy-and-data.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: generated immutable build-info resource and `tauri-plugin-opener` allowlisted release page.
- Produces: `get_build_info() -> BuildInfo` and a truthful “检查更新” action that opens the controlled release page; no silent updater.

- [ ] **Step 1: Write failing About-page tests**

```tsx
it("shows exact version, commit, architecture and private update behavior", async () => {
  render(<AboutNorthstar desktop={desktop} />);
  expect(await screen.findByText("0.2.0")).toBeVisible();
  expect(screen.getByText("aarch64-apple-darwin")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "检查更新" }));
  expect(desktop.openReleasePage).toHaveBeenCalledWith("https://github.com/Weiyuan305/us-stock-quant/releases");
  expect(screen.getByText(/不会静默安装/)).toBeVisible();
});
```

- [ ] **Step 2: Implement immutable build-info command and allowlisted opener**

Rust deserializes the bundled resource at compile/build time and rejects runtime URL overrides. The opener accepts only the exact compiled release origin/path. The UI never claims that a newer version exists unless a signed future manifest feature is implemented; first release copy says “打开私有版本页”。

- [ ] **Step 3: Write installation and privacy documentation**

Installation explains DMG drag/install, Finder first-open confirmation, checksum verification, data locations, backup, complete quit, upgrade replacement, and uninstall/data deletion as separate actions. It must not instruct users to disable Gatekeeper globally or run `xattr -cr` on broad paths.

Privacy documentation lists local-only data, every outbound provider/model category, manual AI cost consent, Keychain behavior, what diagnostics exclude, and the absence of broker execution.

- [ ] **Step 4: Run tests and documentation checks**

Run: `cd frontend && npm test -- --run src/features/settings/desktop/AboutNorthstar.test.tsx && npm run typecheck`

Run: `rg -n "spctl --master-disable|xattr -cr ~|自动下单|共享 API Key" docs README.md && exit 1 || true`

Expected: tests pass and forbidden unsafe instructions/claims are absent.

- [ ] **Step 5: Commit Task 14**

```bash
git add frontend/src-tauri/src/build_info.rs frontend/src-tauri/src/lib.rs frontend/src/features/settings/desktop/AboutNorthstar.tsx frontend/src/features/settings/desktop/AboutNorthstar.test.tsx frontend/src/features/settings/SettingsPage.tsx frontend/src/styles/settings.css docs/desktop-installation.md docs/desktop-privacy-and-data.md README.md
git commit -m "docs: finish private desktop distribution UX"
```

### Task 15: Gate CI, packaged-app acceptance, and second-Mac release

**Files:**
- Create: `.github/workflows/macos-desktop.yml`
- Create: `frontend/e2e/desktop-onboarding.spec.ts`
- Create: `frontend/e2e/desktop-lifecycle.spec.ts`
- Create: `scripts/desktop-acceptance.sh`
- Create: `docs/desktop-acceptance.md`
- Modify: `scripts/verify-no-secret.mjs`
- Modify: `Makefile`
- Modify: `docs/operations.md`

**Interfaces:**
- Consumes: all prior tasks, isolated runtime fixtures, final DMG/checksum/manifest, and a second clean Apple Silicon Mac.
- Produces: repeatable CI-equivalent logs and a signed-off release acceptance record containing no secrets.

- [ ] **Step 1: Add failing packaged onboarding and lifecycle E2E tests**

The onboarding test starts from an empty temporary Application Support directory, uses a fake Keychain adapter plus isolated official-provider fixtures, configures profile/providers/terms, displays exact bootstrap counts, and reaches `/today` only after the server gate. The lifecycle test closes the window, proves Core remains healthy, reopens from tray, pauses/resumes, and fully quits with no child.

Run: `cd frontend && npm run e2e -- desktop-onboarding.spec.ts desktop-lifecycle.spec.ts`

Expected: both fail before the packaged desktop fixtures and lifecycle harness are connected.

- [ ] **Step 2: Add the non-secret macOS CI workflow**

Workflow jobs run on macOS and include:

```yaml
jobs:
  desktop:
    runs-on: macos-14
    steps:
      - uses: actions/checkout@v6
      - uses: actions/setup-python@v6
        with: { python-version: "3.12" }
      - uses: actions/setup-node@v6
        with: { node-version: "22", cache: "npm", cache-dependency-path: frontend/package-lock.json }
      - run: test "$(uname -m)" = arm64
      - run: rustup update stable && rustup default stable && rustup target add aarch64-apple-darwin
      - run: python3 -m venv backend/.venv
      - run: make install
      - run: make verify
      - run: cd frontend && cargo test --manifest-path src-tauri/Cargo.toml
      - run: make desktop-build-ci
      - run: make desktop-verify
      - run: node scripts/verify-no-secret.mjs
```

The current standard `macos-14` runner is explicitly asserted as arm64 before any build. CI uses no real provider/model secrets and does not label fixture results as real acceptance. Upload only the candidate DMG, checksum, manifest, and sanitized test reports with limited retention.

- [ ] **Step 3: Expand secret scanning to desktop artifacts**

The scanner examines Tauri config, Rust sources, PyInstaller specs, generated build-info, mounted bundle text resources, process fixture captures, logs, diagnostics, and manifest. It rejects known environment variable values by hash/string without printing them.

- [ ] **Step 4: Run full local CI-equivalent verification**

Run: `backend/.venv/bin/ruff check backend/src backend/tests`

Run: `backend/.venv/bin/ruff format --check backend/src backend/tests`

Run: `backend/.venv/bin/python -m pytest backend/tests -q`

Run: `cd frontend && npm test -- --run && npm run typecheck && npm run build && npm run e2e`

Run: `cd frontend && cargo test --manifest-path src-tauri/Cargo.toml`

Run: `make desktop-build && make desktop-verify`

Run: `git diff --check && node scripts/verify-no-secret.mjs`

Expected: every command exits zero; opt-in real-provider tests remain separately identified, not silently skipped in the acceptance record.

- [ ] **Step 5: Run first-Mac real acceptance in an isolated runtime**

Use the accepting user's own Keychain entries and current official terms. Execute the real seven-source smoke, 63-symbol ten-year bootstrap, formal publication, INTC trace, all product pages, one explicitly authorized AI depth-1 run, sleep/wake continuation, Core crash restart, Agent crash isolation, backup/restore, and app upgrade. Record counts, timestamps, source receipts, checksums, and safe result ids; never record keys or raw model inputs.

- [ ] **Step 6: Run second clean Apple Silicon Mac acceptance**

On a Mac without Python, Node, repository checkout, or prior Northstar data:

1. Verify the DMG SHA-256 against the manifest.
2. Install by dragging to Applications and open through Finder confirmation.
3. Complete onboarding with that user's credentials and terms.
4. Close the window and verify tray/background work.
5. Sleep, wake, disconnect/reconnect network, and verify persisted task continuation.
6. Run every primary product page and one authorized AI run.
7. Replace the app with the next candidate build and verify database, reports, snapshots, and Keychain suffixes persist.
8. Fully quit and verify no `Northstar`, Core, or Agent process/listener remains.

Any failure reopens the owning task; do not waive it as an environment difference.

- [ ] **Step 7: Commit acceptance automation and documentation**

```bash
git add .github/workflows/macos-desktop.yml frontend/e2e/desktop-onboarding.spec.ts frontend/e2e/desktop-lifecycle.spec.ts scripts/desktop-acceptance.sh scripts/verify-no-secret.mjs docs/desktop-acceptance.md docs/operations.md Makefile
git commit -m "test: gate the private macOS desktop release"
```

- [ ] **Step 8: Review the branch and create a PR without merging**

Run the full verification commands again after the final commit, inspect `git diff us-stock/main...HEAD`, confirm only Northstar files changed, push `codex/macos-apple-silicon-app` to the `us-stock` remote, and create a PR against `us-stock/main`. Report the PR URL, local/remote SHA, CI state, DMG checksum, and any manual gate still pending. Do not merge until the user approves.

## Plan Completion Definition

This plan is complete only when all 15 tasks are checked, the data-authority prerequisite is already merged, local CI-equivalent verification is green, the final DMG passes bundle verification, and a second clean Apple Silicon Mac has completed the real installation/upgrade/lifecycle acceptance. A successful Tauri build or development-machine launch alone is not completion.
