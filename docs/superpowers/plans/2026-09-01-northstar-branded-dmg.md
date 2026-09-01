# Northstar Branded DMG Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Northstar's default Finder volume with the approved dark branded drag-to-Applications DMG while preserving the packaged app's valid ad-hoc signature and all existing acceptance gates.

**Architecture:** Store the editable background as SVG and its deterministic release rendering as PNG beside the Tauri configuration. Let Tauri 2 own Finder layout and DMG creation, use an explicit ad-hoc signing identity instead of `--no-sign`, and verify only the app mounted from the final DMG because Tauri removes its intermediate `.app` after bundling.

**Tech Stack:** Tauri 2, zsh, macOS `sips`/`hdiutil`/`codesign`, Python 3.12 pytest, Finder.

## Global Constraints

- Build and ship only `aarch64-apple-darwin` for macOS 13 or newer.
- The Finder window is exactly 680 × 420 with app position `(180, 260)` and Applications position `(500, 260)`.
- The visible copy is `NORTHSTAR`, `投资研究，从这里开始`, and `将 Northstar 拖到“应用程序”文件夹`.
- The background is dark navy with restrained star points and one blue drag arrow; no second action or promotional copy is added.
- Use Tauri's existing DMG bundler; add no npm, Homebrew, Python, or network dependency.
- Use ad-hoc signing identity `-`; do not use `tauri bundle --no-sign` because the resulting app fails strict resource-signature verification.
- Do not modify application screens, credentials, Core, Agent, onboarding, or automatic installation behavior.
- The final artifact remains `dist/Northstar-0.2.0-arm64.dmg`.

---

### Task 1: Branded background and Tauri layout contract

**Files:**
- Create: `backend/tests/scripts/test_macos_desktop_packaging.py`
- Create: `frontend/src-tauri/dmg/background.svg`
- Create: `frontend/src-tauri/dmg/background.png`
- Modify: `frontend/src-tauri/tauri.conf.json`

**Interfaces:**
- Consumes: Tauri `bundle.macOS.dmg` and macOS ad-hoc identity configuration.
- Produces: a 680 × 420 PNG at `dmg/background.png`, editable SVG source, exact Finder coordinates, and `signingIdentity: "-"` for Task 2.

- [ ] **Step 1: Write the failing packaging-layout tests**

```python
import json
import struct
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _png_size(path: Path) -> tuple[int, int]:
    payload = path.read_bytes()
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", payload[16:24])


def test_tauri_dmg_layout_matches_approved_design() -> None:
    config = json.loads(
        (PROJECT_ROOT / "frontend/src-tauri/tauri.conf.json").read_text()
    )
    macos = config["bundle"]["macOS"]
    assert macos["signingIdentity"] == "-"
    assert macos["hardenedRuntime"] is False
    assert macos["dmg"] == {
        "background": "dmg/background.png",
        "windowSize": {"width": 680, "height": 420},
        "appPosition": {"x": 180, "y": 260},
        "applicationFolderPosition": {"x": 500, "y": 260},
    }


def test_dmg_background_is_release_sized_and_has_editable_source() -> None:
    svg = PROJECT_ROOT / "frontend/src-tauri/dmg/background.svg"
    png = PROJECT_ROOT / "frontend/src-tauri/dmg/background.png"
    assert svg.is_file()
    assert "投资研究，从这里开始" in svg.read_text()
    assert "将 Northstar 拖到“应用程序”文件夹" in svg.read_text()
    assert _png_size(png) == (680, 420)
```

- [ ] **Step 2: Run the test and verify RED**

Run: `backend/.venv/bin/pytest -q backend/tests/scripts/test_macos_desktop_packaging.py`

Expected: FAIL because the DMG configuration and background assets do not exist.

- [ ] **Step 3: Add the exact Tauri DMG configuration**

Add this under `bundle.macOS` in `frontend/src-tauri/tauri.conf.json`:

```json
"signingIdentity": "-",
"hardenedRuntime": false,
"dmg": {
  "background": "dmg/background.png",
  "windowSize": { "width": 680, "height": 420 },
  "appPosition": { "x": 180, "y": 260 },
  "applicationFolderPosition": { "x": 500, "y": 260 }
}
```

- [ ] **Step 4: Add the editable background source**

Create `frontend/src-tauri/dmg/background.svg` with this complete release composition:

```svg
<svg xmlns="http://www.w3.org/2000/svg" width="680" height="420" viewBox="0 0 680 420">
  <defs>
    <linearGradient id="surface" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#08101B"/>
      <stop offset="0.62" stop-color="#111B2B"/>
      <stop offset="1" stop-color="#0A1220"/>
    </linearGradient>
    <radialGradient id="glow" cx="50%" cy="67%" r="42%">
      <stop offset="0" stop-color="#2577E8" stop-opacity="0.30"/>
      <stop offset="0.52" stop-color="#176FD1" stop-opacity="0.08"/>
      <stop offset="1" stop-color="#176FD1" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="arrow" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="#70AAFF" stop-opacity="0.12"/>
      <stop offset="0.2" stop-color="#70AAFF" stop-opacity="0.9"/>
      <stop offset="1" stop-color="#70AAFF"/>
    </linearGradient>
    <filter id="softGlow" x="-40%" y="-300%" width="180%" height="700%">
      <feGaussianBlur stdDeviation="5"/>
    </filter>
  </defs>
  <rect width="680" height="420" fill="url(#surface)"/>
  <rect width="680" height="420" fill="url(#glow)"/>
  <g fill="#B9D7FF" opacity="0.20">
    <circle cx="56" cy="77" r="1"/><circle cx="128" cy="144" r="1"/>
    <circle cx="226" cy="56" r="1"/><circle cx="307" cy="163" r="1"/>
    <circle cx="406" cy="67" r="1"/><circle cx="538" cy="136" r="1"/>
    <circle cx="617" cy="75" r="1"/><circle cx="642" cy="210" r="1"/>
    <circle cx="79" cy="230" r="1"/><circle cx="579" cy="337" r="1"/>
  </g>
  <text x="340" y="52" text-anchor="middle" fill="#70AAFF"
        font-family="-apple-system, BlinkMacSystemFont, Helvetica Neue, sans-serif"
        font-size="11" font-weight="700" letter-spacing="3">NORTHSTAR</text>
  <text x="340" y="91" text-anchor="middle" fill="#F5F8FC"
        font-family="-apple-system, BlinkMacSystemFont, PingFang SC, Helvetica Neue, sans-serif"
        font-size="24" font-weight="650" letter-spacing="-0.8">投资研究，从这里开始</text>
  <text x="340" y="121" text-anchor="middle" fill="#AAB7C8"
        font-family="-apple-system, BlinkMacSystemFont, PingFang SC, Helvetica Neue, sans-serif"
        font-size="13">将 Northstar 拖到“应用程序”文件夹</text>
  <path d="M276 260 H407" stroke="#70AAFF" stroke-width="12" opacity="0.16"
        stroke-linecap="round" filter="url(#softGlow)"/>
  <path d="M276 260 H402" stroke="url(#arrow)" stroke-width="2" stroke-linecap="round"/>
  <path d="M394 252 L403 260 L394 268" fill="none" stroke="#70AAFF"
        stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
  <g fill="#70AAFF" opacity="0.42">
    <circle cx="315" cy="260" r="2"/><circle cx="340" cy="260" r="2"/>
    <circle cx="365" cy="260" r="2"/>
  </g>
</svg>
```

- [ ] **Step 5: Render and validate the release PNG**

Run:

```bash
sips -s format png \
  frontend/src-tauri/dmg/background.svg \
  --out frontend/src-tauri/dmg/background.png
```

Expected: `background.png` is created at exactly 680 × 420.

- [ ] **Step 6: Run the focused test and verify GREEN**

Run: `backend/.venv/bin/pytest -q backend/tests/scripts/test_macos_desktop_packaging.py`

Expected: 2 tests pass.

- [ ] **Step 7: Commit the layout contract**

```bash
git add backend/tests/scripts/test_macos_desktop_packaging.py \
  frontend/src-tauri/dmg/background.svg \
  frontend/src-tauri/dmg/background.png \
  frontend/src-tauri/tauri.conf.json
git commit -m "feat: add branded Northstar DMG layout"
```

### Task 2: Tauri-owned DMG build and mounted-artifact verification

**Files:**
- Modify: `backend/tests/scripts/test_macos_desktop_packaging.py`
- Modify: `scripts/build-macos-desktop.sh`
- Modify: `scripts/verify-macos-desktop.sh`

**Interfaces:**
- Consumes: the signed Tauri DMG configuration and background produced by Task 1.
- Produces: `dist/Northstar-0.2.0-arm64.dmg` built by Tauri, and mounted-volume verification of its app, background, `.DS_Store`, and `/Applications` alias.

- [ ] **Step 1: Add failing build-path contract tests**

Append:

```python
def test_release_build_uses_signed_tauri_dmg_bundler() -> None:
    script = (PROJECT_ROOT / "scripts/build-macos-desktop.sh").read_text()
    assert "npx tauri bundle --bundles dmg" in script
    assert "--no-sign" not in script
    assert "Northstar_0.2.0_aarch64.dmg" in script
    assert "hdiutil create" not in script
    assert "-srcfolder" not in script


def test_verifier_checks_drag_install_volume_contract() -> None:
    script = (PROJECT_ROOT / "scripts/verify-macos-desktop.sh").read_text()
    assert 'readlink "$verify_mount/Applications"' in script
    assert '"$verify_mount/.background/background.png"' in script
    assert '"$verify_mount/.DS_Store"' in script
```

- [ ] **Step 2: Run the test and verify RED**

Run: `backend/.venv/bin/pytest -q backend/tests/scripts/test_macos_desktop_packaging.py`

Expected: 2 new tests fail because the build still uses raw `hdiutil` and verification does not inspect Finder layout resources.

- [ ] **Step 3: Replace raw DMG creation with the signed Tauri bundle**

In `scripts/build-macos-desktop.sh`, retain the existing sidecar and `tauri build --bundles app` stages, verify the intermediate app signature, then replace the `dmg-root` block with:

```zsh
desktop_tauri_dmg="$desktop_project_root/frontend/src-tauri/target/release/bundle/dmg/Northstar_${desktop_version}_aarch64.dmg"
/bin/rm -rf "$desktop_project_root/frontend/src-tauri/target/release/bundle/dmg"
cd "$desktop_project_root/frontend"
npx tauri bundle --bundles dmg
cd "$desktop_project_root"
if [[ ! -f "$desktop_tauri_dmg" ]]; then
  print -u2 "Tauri did not produce the expected Apple Silicon DMG."
  exit 1
fi
/bin/cp "$desktop_tauri_dmg" "$desktop_dmg"
```

Remove `desktop_dmg_root`, `ditto`, `ln -s`, and `hdiutil create`. Do not pass `--no-sign`; Tauri must use `bundle.macOS.signingIdentity: "-"`.

- [ ] **Step 4: Verify only the final mounted app and Finder contract**

In `scripts/verify-macos-desktop.sh`:

- remove the pre-mount dependency on `target/release/bundle/macos/Northstar.app` because Tauri cleans that intermediate app after producing a DMG;
- after mounting, add:

```zsh
test -d "$verify_mounted_app"
test -L "$verify_mount/Applications"
[[ "$(/usr/bin/readlink "$verify_mount/Applications")" = "/Applications" ]]
test -f "$verify_mount/.background/background.png"
test -f "$verify_mount/.DS_Store"
/usr/bin/file "$verify_mounted_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -q arm64
/usr/bin/lipo -archs "$verify_mounted_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -qx arm64
/usr/bin/codesign --verify --deep --strict --verbose=2 "$verify_mounted_app"
/usr/bin/otool -L "$verify_mounted_app/Contents/MacOS/northstar-desktop" >/dev/null
```

- [ ] **Step 5: Run the focused tests and shell syntax checks**

```bash
backend/.venv/bin/pytest -q backend/tests/scripts/test_macos_desktop_packaging.py
zsh -n scripts/build-macos-desktop.sh
zsh -n scripts/verify-macos-desktop.sh
```

Expected: 4 tests pass and both scripts parse successfully.

- [ ] **Step 6: Commit the release path**

```bash
git add backend/tests/scripts/test_macos_desktop_packaging.py \
  scripts/build-macos-desktop.sh \
  scripts/verify-macos-desktop.sh
git commit -m "build: package signed branded Northstar DMG"
```

### Task 3: Full package, Finder, and regression acceptance

**Files:**
- Verify: `frontend/src-tauri/dmg/background.svg`
- Verify: `frontend/src-tauri/dmg/background.png`
- Verify: `frontend/src-tauri/tauri.conf.json`
- Verify: `scripts/build-macos-desktop.sh`
- Produce: `dist/Northstar-0.2.0-arm64.dmg`
- Produce: `dist/Northstar-0.2.0-arm64.dmg.sha256`
- Produce: `dist/Northstar-0.2.0-manifest.json`

**Interfaces:**
- Consumes: the branded layout and signed Tauri release path from Tasks 1–2.
- Produces: a verified Apple Silicon installer and real Finder evidence matching selected direction B.

- [ ] **Step 1: Run source-level regression gates**

```bash
backend/.venv/bin/pytest -q backend/tests/scripts/test_macos_desktop_packaging.py \
  backend/tests/scripts/test_cli_desktop_serve.py \
  backend/tests/api/test_desktop_onboarding_endpoints.py
cd frontend && npm test -- --run && npm run typecheck && npm run build
cargo test --manifest-path frontend/src-tauri/Cargo.toml
cargo clippy --manifest-path frontend/src-tauri/Cargo.toml --all-targets -- -D warnings
node scripts/verify-no-secret.mjs
git diff --check
```

Expected: all commands exit 0; frontend reports 47 passing files and at least 302 passing tests; Rust has no failure; secret scan prints `No provider secrets found.`

- [ ] **Step 2: Build the clean installer in real macOS context**

Run: `make desktop-build`

Expected: Tauri generates the branded DMG, and the final manifest commit equals `git rev-parse HEAD`.

- [ ] **Step 3: Run mounted static and dynamic package gates**

```bash
make desktop-verify
make desktop-acceptance
```

Expected: both exit 0, including mounted app signature, arm64 architecture, Core/Agent self-tests, authenticated random-port Core health, and native WebView render.

- [ ] **Step 4: Perform real Finder visual acceptance**

Mount `dist/Northstar-0.2.0-arm64.dmg` read-only, open its volume in Finder, and verify:

- Finder chrome is hidden and window size is compact;
- dark branded background, headline, instruction, and arrow are visible;
- Northstar is left and Applications is right;
- labels and arrow do not overlap;
- the Applications alias resolves to `/Applications`;
- no drag is performed and no installed app is overwritten.

Capture the actual Finder window for review, then close Finder and detach the image.

- [ ] **Step 5: Record artifact identity and clean runtime state**

```bash
shasum -a 256 dist/Northstar-0.2.0-arm64.dmg
cat dist/Northstar-0.2.0-arm64.dmg.sha256
cat dist/Northstar-0.2.0-manifest.json
git rev-parse HEAD
git status --short --branch
ps aux | rg '[N]orthstar|northstar-core|northstar-agent'
```

Expected: all three SHA values match, manifest commit equals HEAD, the worktree is clean, and only the inspection commands themselves appear in the process check.
