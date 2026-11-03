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
accept_app_output="$accept_home/app.stdout"
accept_app_error="$accept_home/app.stderr"
accept_core_pid=""
accept_app_pid=""
accept_stage="initial checks"

accept_cleanup() {
  if [[ -n "$accept_app_pid" ]] && /bin/kill -0 "$accept_app_pid" 2>/dev/null; then
    /bin/kill "$accept_app_pid" 2>/dev/null || true
    wait "$accept_app_pid" 2>/dev/null || true
  fi
  if [[ -n "$accept_core_pid" ]] && /bin/kill -0 "$accept_core_pid" 2>/dev/null; then
    /bin/kill "$accept_core_pid" 2>/dev/null || true
    wait "$accept_core_pid" 2>/dev/null || true
  fi
  /usr/bin/hdiutil detach "$accept_mount" -quiet >/dev/null 2>&1 || true
  /bin/rm -rf "$accept_mount" "$accept_home" "$accept_runtime"
}
trap accept_cleanup EXIT INT TERM
trap 'print -u2 "Northstar packaged acceptance failed during: $accept_stage"' ERR

accept_attach_dmg() {
  local accept_image="$1"
  local accept_mountpoint="$2"
  local accept_attach_attempt

  for accept_attach_attempt in 1 2 3; do
    if /usr/bin/hdiutil attach "$accept_image" -mountpoint "$accept_mountpoint" -nobrowse -readonly; then
      return 0
    fi
    print -u2 "DMG attach attempt $accept_attach_attempt of 3 failed."
    /usr/bin/hdiutil detach "$accept_mountpoint" -force >/dev/null 2>&1 || true
    if (( accept_attach_attempt < 3 )); then
      /bin/sleep "$accept_attach_attempt"
    fi
  done

  print -u2 "Unable to attach the Northstar DMG after 3 attempts."
  return 1
}

accept_stage="artifact integrity"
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

accept_attach_dmg "$accept_dmg" "$accept_mount"
accept_stage="bundle structure"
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

accept_stage="Core readiness"
accept_token="$(/usr/bin/uuidgen | /usr/bin/tr -d '-')$(/usr/bin/uuidgen | /usr/bin/tr -d '-')"
/usr/bin/printf '{"session_token":"%s","runtime":"%s","secrets":{},"non_secret":{"news_background_enabled":false}}\n' \
  "$accept_token" "$accept_runtime" > "$accept_home/launch.json"
HOME="$accept_home" PATH="/usr/bin:/bin" "$accept_core" desktop-serve --launch-stdin \
  < "$accept_home/launch.json" > "$accept_output" 2> "$accept_error" &
accept_core_pid="$!"

accept_port=""
for _ in {1..120}; do
  if ! /bin/kill -0 "$accept_core_pid" 2>/dev/null; then
    /bin/echo "Packaged Core exited before readiness." >&2
    exit 1
  fi
  accept_port="$(/usr/bin/sed -n 's/.*"port":\([0-9][0-9]*\).*/\1/p' "$accept_output" | /usr/bin/head -1)"
  [[ -n "$accept_port" ]] && break
  /bin/sleep 0.25
done
[[ -n "$accept_port" ]]
accept_ready_line="$(/usr/bin/head -1 "$accept_output")"
/usr/bin/printf '%s\n' "$accept_ready_line" | /usr/bin/grep -Eq '^\{"event":"ready","pid":[0-9]+,"port":[0-9]+\}$'
accept_ready_pid="$(/usr/bin/printf '%s\n' "$accept_ready_line" | /usr/bin/sed -n 's/.*"pid":\([0-9][0-9]*\).*/\1/p')"
[[ "$accept_ready_pid" = "$accept_core_pid" ]]

accept_stage="authenticated Core health"
accept_unauthorized="$(/usr/bin/curl -sS -o "$accept_home/unauthorized.json" -w '%{http_code}' "http://127.0.0.1:$accept_port/api/v1/health")"
accept_authorized="$(/usr/bin/curl -sS -H "X-Northstar-Session: $accept_token" -o "$accept_home/health.json" -w '%{http_code}' "http://127.0.0.1:$accept_port/api/v1/health")"
[[ "$accept_unauthorized" = "401" ]]
[[ "$accept_authorized" = "200" ]]
/usr/bin/grep -q '"status":"ok"' "$accept_home/health.json"

accept_stage="desktop live-only boundary"
accept_demo_query_status="$(/usr/bin/curl -sS \
  -H "X-Northstar-Session: $accept_token" \
  -o "$accept_home/demo-query.json" \
  -w '%{http_code}' \
  "http://127.0.0.1:$accept_port/api/v1/data/status?mode=%64emo")"
accept_demo_body_status="$(/usr/bin/curl -sS \
  -X POST \
  -H "X-Northstar-Session: $accept_token" \
  -H "Content-Type: application/json" \
  -d '{"mode":"demo"}' \
  -o "$accept_home/demo-body.json" \
  -w '%{http_code}' \
  "http://127.0.0.1:$accept_port/api/v1/data/refresh")"
[[ "$accept_demo_query_status" = "403" ]]
[[ "$accept_demo_body_status" = "403" ]]
/usr/bin/grep -q '"code":"desktop_live_only"' "$accept_home/demo-query.json"
/usr/bin/grep -q '"code":"desktop_live_only"' "$accept_home/demo-body.json"

accept_stage="packaged API contract"
accept_openapi_status="$(/usr/bin/curl -sS \
  -H "X-Northstar-Session: $accept_token" \
  -o "$accept_home/openapi.json" \
  -w '%{http_code}' \
  "http://127.0.0.1:$accept_port/openapi.json")"
[[ "$accept_openapi_status" = "200" ]]
/usr/bin/grep -Fq '"/api/v1/research/factors/{factor_version_id}/evidence"' \
  "$accept_home/openapi.json"
if /usr/bin/grep -Eqi '"/api/v1/[^"]*(orders?|brokers?)[^"]*"[[:space:]]*:' \
  "$accept_home/openapi.json"; then
  /bin/echo "Packaged Core unexpectedly exposes a broker/order API path." >&2
  exit 1
fi

/bin/kill "$accept_core_pid"
wait "$accept_core_pid" 2>/dev/null || true
accept_core_pid=""
if /usr/sbin/lsof -nP -iTCP:8000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q Northstar; then
  /bin/echo "Northstar unexpectedly owns fixed port 8000." >&2
  exit 1
fi

accept_stage="native WebView render"
if /usr/bin/pgrep -x northstar-desktop >/dev/null 2>&1; then
  /bin/echo "Close the running Northstar app before packaged acceptance." >&2
  exit 1
fi
HOME="$accept_home" CFFIXED_USER_HOME="$accept_home" PATH="/usr/bin:/bin" \
  "$accept_app/Contents/MacOS/northstar-desktop" > "$accept_app_output" 2> "$accept_app_error" &
accept_app_pid="$!"
for _ in {1..120}; do
  if ! /bin/kill -0 "$accept_app_pid" 2>/dev/null; then
    /bin/echo "Northstar app exited before the frontend rendered." >&2
    exit 1
  fi
  /usr/bin/grep -qx '{"event":"frontend_ready"}' "$accept_app_output" && break
  /bin/sleep 0.25
done
/usr/bin/grep -qx '{"event":"frontend_ready"}' "$accept_app_output"
/bin/kill "$accept_app_pid"
wait "$accept_app_pid" 2>/dev/null || true
accept_app_pid=""

/bin/echo "Northstar packaged acceptance passed: $accept_dmg"
