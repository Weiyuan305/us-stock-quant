#!/bin/zsh
set -euo pipefail

verify_project_root="${0:A:h:h}"
verify_version="0.2.0"
verify_app="$verify_project_root/frontend/src-tauri/target/release/bundle/macos/Northstar.app"
verify_dmg="$verify_project_root/dist/Northstar-${verify_version}-arm64.dmg"
verify_manifest="$verify_project_root/dist/Northstar-${verify_version}-manifest.json"
verify_mount="$(mktemp -d /private/tmp/northstar-dmg.XXXXXX)"
verify_home="$(mktemp -d /private/tmp/northstar-home.XXXXXX)"
trap '/usr/bin/hdiutil detach "$verify_mount" -quiet >/dev/null 2>&1 || true; rm -rf "$verify_mount" "$verify_home"' EXIT

test -d "$verify_app"
test -f "$verify_dmg"
test -f "$verify_manifest"
/usr/bin/file "$verify_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -q arm64
/usr/bin/lipo -archs "$verify_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -qx arm64
/usr/bin/codesign --verify --deep --strict --verbose=2 "$verify_app"
/usr/bin/otool -L "$verify_app/Contents/MacOS/northstar-desktop" >/dev/null
/usr/bin/shasum -a 256 -c <(/bin/echo "$(cat "$verify_dmg.sha256")  $verify_dmg")
/usr/bin/hdiutil attach "$verify_dmg" -mountpoint "$verify_mount" -nobrowse -readonly -quiet
verify_mounted_app="$verify_mount/Northstar.app"
test -d "$verify_mounted_app"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$verify_mounted_app"
verify_core="$verify_mounted_app/Contents/Resources/northstar-core/northstar-core"
verify_agent="$verify_mounted_app/Contents/Resources/northstar-agent/northstar-agent"
HOME="$verify_home" PATH="/usr/bin:/bin" "$verify_core" --self-test
HOME="$verify_home" PATH="/usr/bin:/bin" "$verify_agent" --self-test
if /usr/sbin/lsof -nP -iTCP:8000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q Northstar; then
  print -u2 "A bundled Northstar process unexpectedly listens on fixed port 8000."
  exit 1
fi
mkdir -p "$verify_home/Library/Logs/Northstar"
node "$verify_project_root/scripts/verify-no-secret.mjs"
node "$verify_project_root/scripts/verify-no-secret.mjs" \
  "$verify_core" \
  "$verify_agent" \
  "$verify_mounted_app/Contents/Resources/build-info.json" \
  "$verify_mounted_app/Contents/Resources/northstar-core/_internal/frontend" \
  "$verify_manifest" \
  "$verify_home/Library/Logs/Northstar"
print "Northstar desktop verification passed: $verify_dmg"
