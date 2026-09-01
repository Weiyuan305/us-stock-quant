#!/bin/zsh
set -euo pipefail

verify_project_root="${0:A:h:h}"
verify_version="0.2.0"
verify_dmg="$verify_project_root/dist/Northstar-${verify_version}-arm64.dmg"
verify_manifest="$verify_project_root/dist/Northstar-${verify_version}-manifest.json"
verify_mount="$(mktemp -d /private/tmp/northstar-dmg.XXXXXX)"
verify_home="$(mktemp -d /private/tmp/northstar-home.XXXXXX)"
trap '/usr/bin/hdiutil detach "$verify_mount" -quiet >/dev/null 2>&1 || true; rm -rf "$verify_mount" "$verify_home"' EXIT

verify_attach_dmg() {
  local verify_image="$1"
  local verify_mountpoint="$2"
  local verify_attach_attempt

  for verify_attach_attempt in 1 2 3; do
    if /usr/bin/hdiutil attach "$verify_image" -mountpoint "$verify_mountpoint" -nobrowse -readonly; then
      return 0
    fi
    print -u2 "DMG attach attempt $verify_attach_attempt of 3 failed."
    /usr/bin/hdiutil detach "$verify_mountpoint" -force >/dev/null 2>&1 || true
    if (( verify_attach_attempt < 3 )); then
      /bin/sleep "$verify_attach_attempt"
    fi
  done

  print -u2 "Unable to attach the Northstar DMG after 3 attempts."
  return 1
}

test -f "$verify_dmg"
test -f "$verify_manifest"
/usr/bin/shasum -a 256 -c <(/bin/echo "$(cat "$verify_dmg.sha256")  $verify_dmg")
verify_attach_dmg "$verify_dmg" "$verify_mount"
verify_mounted_app="$verify_mount/Northstar.app"
test -d "$verify_mounted_app"
test -L "$verify_mount/Applications"
[[ "$(/usr/bin/readlink "$verify_mount/Applications")" = "/Applications" ]]
test -f "$verify_mount/.background/background.png"
test -f "$verify_mount/.DS_Store"
/usr/bin/file "$verify_mounted_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -q arm64
/usr/bin/lipo -archs "$verify_mounted_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -qx arm64
/usr/bin/codesign --verify --deep --strict --verbose=2 "$verify_mounted_app"
/usr/bin/otool -L "$verify_mounted_app/Contents/MacOS/northstar-desktop" >/dev/null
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
