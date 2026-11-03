#!/bin/zsh
set -euo pipefail

desktop_project_root="${0:A:h:h}"
desktop_python="$desktop_project_root/backend/.venv/bin/python"
desktop_pyinstaller="$desktop_project_root/backend/.venv/bin/pyinstaller"
desktop_version="0.2.0"
desktop_release_url="https://github.com/Weiyuan305/us-stock-quant/releases"
desktop_commit="$(git -C "$desktop_project_root" rev-parse HEAD)"
desktop_base_ref="${NORTHSTAR_BASE_REF:-us-stock/main}"
desktop_dirty="$(git -C "$desktop_project_root" status --porcelain)"
desktop_dist="$desktop_project_root/dist"
desktop_build="$desktop_project_root/build/desktop"
export PYINSTALLER_CONFIG_DIR="$desktop_build/pyinstaller-cache"

if [[ "$(uname -s)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
  print -u2 "Northstar release builds require macOS Apple Silicon."
  exit 1
fi
if [[ -n "$desktop_dirty" && "${NORTHSTAR_ALLOW_DIRTY_BUILD:-0}" != "1" ]]; then
  print -u2 "Northstar release builds require a clean Git tree."
  exit 1
fi
if [[ "$($desktop_python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" != "3.12" ]]; then
  print -u2 "Northstar sidecars require Python 3.12."
  exit 1
fi
if ! git -C "$desktop_project_root" rev-parse --verify --quiet "$desktop_base_ref^{commit}" >/dev/null; then
  print -u2 "Northstar could not resolve the required base commit: $desktop_base_ref"
  exit 1
fi
if ! git -C "$desktop_project_root" merge-base --is-ancestor "$desktop_base_ref" HEAD; then
  print -u2 "The desktop branch must include $desktop_base_ref."
  exit 1
fi
for desktop_secret_name in ALPACA_API_KEY ALPACA_SECRET_KEY TWELVE_DATA_API_KEY FINNHUB_API_KEY MASSIVE_API_KEY MARKETAUX_API_TOKEN ALPHA_VANTAGE_API_KEY SEC_USER_AGENT NEWS_AI_API_KEY OPENAI_API_KEY OPENAI_COMPATIBLE_API_KEY; do
  if [[ -n "${(P)desktop_secret_name:-}" ]]; then
    print -u2 "Provider environment variables must be unset for release builds."
    exit 1
  fi
done
if [[ ! -x "$desktop_pyinstaller" ]]; then
  print -u2 "PyInstaller is not installed in backend/.venv."
  exit 1
fi

mkdir -p "$desktop_build/core" "$desktop_build/agent" "$desktop_dist"
cd "$desktop_project_root/frontend"
npm run build
if /usr/bin/grep -Eq '(src|href)="/' dist/index.html; then
  print -u2 "Desktop frontend assets must use relative URLs."
  exit 1
fi
cd "$desktop_project_root"
$desktop_python scripts/generate-build-info.py \
  --version "$desktop_version" \
  --commit "$desktop_commit" \
  --release-url "$desktop_release_url" \
  --output build/desktop/build-info.json

$desktop_pyinstaller --noconfirm --clean \
  --distpath "$desktop_build/core" \
  --workpath "$desktop_build/work-core" \
  packaging/northstar-core.spec
$desktop_pyinstaller --noconfirm --clean \
  --distpath "$desktop_build/agent" \
  --workpath "$desktop_build/work-agent" \
  packaging/northstar-agent.spec

# QuantStats and skfolio are CI-only numerical oracles. Keep them out of the
# shipped Core until an explicit package-size and startup review approves them.
desktop_validation_payload="$(/usr/bin/find \
  "$desktop_build/core" "$desktop_build/agent" \
  \( -iname '*quantstats*' -o -iname '*skfolio*' \) -print)"
if [[ -n "$desktop_validation_payload" ]]; then
  print -u2 "CI-only validation packages were unexpectedly bundled in the desktop Core."
  print -u2 "$desktop_validation_payload"
  exit 1
fi

"$desktop_build/core/northstar-core/northstar-core" --self-test
"$desktop_build/agent/northstar-agent/northstar-agent" --self-test

cd "$desktop_project_root/frontend"
npx tauri build --bundles app

desktop_app="$desktop_project_root/frontend/src-tauri/target/release/bundle/macos/Northstar.app"
desktop_dmg="$desktop_dist/Northstar-${desktop_version}-arm64.dmg"
desktop_dmg_settings="$desktop_project_root/packaging/northstar-dmg-settings.py"
desktop_dmg_background="$desktop_project_root/frontend/src-tauri/dmg/background.png"
desktop_volume_icon="$desktop_project_root/frontend/src-tauri/icons/icon.icns"
/usr/bin/codesign --force --deep --sign - "$desktop_app"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$desktop_app"
/bin/rm -f "$desktop_dmg"
"$desktop_python" -m dmgbuild \
  -s "$desktop_dmg_settings" \
  -D "app=$desktop_app" \
  -D "background=$desktop_dmg_background" \
  -D "volume_icon=$desktop_volume_icon" \
  Northstar \
  "$desktop_dmg"
if [[ ! -f "$desktop_dmg" ]]; then
  print -u2 "dmgbuild did not produce the expected Apple Silicon DMG."
  exit 1
fi
/usr/bin/shasum -a 256 "$desktop_dmg" | /usr/bin/awk '{print $1}' > "$desktop_dmg.sha256"
$desktop_python -c 'import json,sys; from pathlib import Path; dmg=Path(sys.argv[1]); checksum=Path(str(dmg)+".sha256").read_text().strip(); info=json.loads(Path(sys.argv[2]).read_text()); Path(sys.argv[3]).write_text(json.dumps({**info,"artifact":dmg.name,"sha256":checksum},sort_keys=True,separators=(",",":")))' "$desktop_dmg" "$desktop_build/build-info.json" "$desktop_dist/Northstar-${desktop_version}-manifest.json"
cp "$desktop_project_root/scripts/desktop-acceptance.sh" "$desktop_dist/Northstar-${desktop_version}-acceptance.sh"
chmod +x "$desktop_dist/Northstar-${desktop_version}-acceptance.sh"

print "Northstar desktop candidate: $desktop_dmg"
