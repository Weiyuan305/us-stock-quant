#!/bin/zsh
set -euo pipefail

accept_script_dir="${0:A:h}"
accept_version="0.2.0"
accept_dmg="${1:-$accept_script_dir/../dist/Northstar-${accept_version}-arm64.dmg}"
accept_directory="${accept_dmg:h}"
accept_checksum="$accept_dmg.sha256"
accept_manifest="$accept_directory/Northstar-${accept_version}-manifest.json"
accept_mount="$(mktemp -d /private/tmp/northstar-accept-mount.XXXXXX)"
accept_home="$(mktemp -d /private/tmp/northstar-accept-home.XXXXXX)"
accept_runtime="$(mktemp -d /private/tmp/northstar-accept-runtime.XXXXXX)"
accept_output="$accept_home/core.stdout"
accept_error="$accept_home/core.stderr"
accept_pid=""

accept_cleanup() {
  if [[ -n "$accept_pid" ]] && /bin/kill -0 "$accept_pid" 2>/dev/null; then
    /bin/kill "$accept_pid" 2>/dev/null || true
    wait "$accept_pid" 2>/dev/null || true
  fi
  /usr/bin/hdiutil detach "$accept_mount" -quiet >/dev/null 2>&1 || true
  /bin/rm -rf "$accept_mount" "$accept_home" "$accept_runtime"
}
trap accept_cleanup EXIT INT TERM

test "$(uname -s)" = Darwin
test "$(uname -m)" = arm64
test -f "$accept_dmg"
test -f "$accept_checksum"
test -f "$accept_manifest"

accept_expected="$(/usr/bin/tr -d '[:space:]' < "$accept_checksum")"
accept_actual="$(/usr/bin/shasum -a 256 "$accept_dmg" | /usr/bin/awk '{print $1}')"
accept_manifest_checksum="$(/usr/bin/plutil -extract sha256 raw -o - "$accept_manifest")"
accept_manifest_target="$(/usr/bin/plutil -extract target raw -o - "$accept_manifest")"
[[ "$accept_actual" = "$accept_expected" && "$accept_actual" = "$accept_manifest_checksum" ]]
[[ "$accept_manifest_target" = "aarch64-apple-darwin" ]]

/usr/bin/hdiutil attach "$accept_dmg" -mountpoint "$accept_mount" -nobrowse -readonly -quiet
accept_app="$accept_mount/Northstar.app"
accept_core="$accept_app/Contents/Resources/northstar-core/northstar-core"
accept_agent="$accept_app/Contents/Resources/northstar-agent/northstar-agent"
test -x "$accept_core"
test -x "$accept_agent"
/usr/bin/file "$accept_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -q arm64
/usr/bin/lipo -archs "$accept_app/Contents/MacOS/northstar-desktop" | /usr/bin/grep -qx arm64
/usr/bin/codesign --verify --deep --strict --verbose=2 "$accept_app"

HOME="$accept_home" PATH="/usr/bin:/bin" "$accept_core" --self-test
HOME="$accept_home" PATH="/usr/bin:/bin" "$accept_agent" --self-test

accept_token="$(/usr/bin/uuidgen | /usr/bin/tr -d '-')$(/usr/bin/uuidgen | /usr/bin/tr -d '-')"
/usr/bin/printf '{"session_token":"%s","runtime":"%s","secrets":{},"non_secret":{"news_background_enabled":false}}\n' \
  "$accept_token" "$accept_runtime" > "$accept_home/launch.json"
HOME="$accept_home" PATH="/usr/bin:/bin" "$accept_core" desktop-serve --launch-stdin \
  < "$accept_home/launch.json" > "$accept_output" 2> "$accept_error" &
accept_pid="$!"

accept_port=""
for _ in {1..120}; do
  if ! /bin/kill -0 "$accept_pid" 2>/dev/null; then
    /bin/echo "Packaged Core exited before readiness." >&2
    exit 1
  fi
  accept_port="$(/usr/bin/sed -n 's/.*"port":\([0-9][0-9]*\).*/\1/p' "$accept_output" | /usr/bin/head -1)"
  [[ -n "$accept_port" ]] && break
  /bin/sleep 0.25
done
[[ -n "$accept_port" ]]

accept_unauthorized="$(/usr/bin/curl -sS -o "$accept_home/unauthorized.json" -w '%{http_code}' "http://127.0.0.1:$accept_port/api/v1/health")"
accept_authorized="$(/usr/bin/curl -sS -H "X-Northstar-Session: $accept_token" -o "$accept_home/health.json" -w '%{http_code}' "http://127.0.0.1:$accept_port/api/v1/health")"
[[ "$accept_unauthorized" = "401" ]]
[[ "$accept_authorized" = "200" ]]
/usr/bin/grep -q '"status":"ok"' "$accept_home/health.json"

/bin/kill "$accept_pid"
wait "$accept_pid" 2>/dev/null || true
accept_pid=""
if /usr/sbin/lsof -nP -iTCP:8000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q Northstar; then
  /bin/echo "Northstar unexpectedly owns fixed port 8000." >&2
  exit 1
fi

/bin/echo "Northstar packaged acceptance passed: $accept_dmg"
