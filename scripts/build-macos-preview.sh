#!/bin/zsh
set -euo pipefail

preview_project_root="${0:A:h:h}"
preview_frontend_root="$preview_project_root/frontend"
preview_app="$preview_frontend_root/src-tauri/target/release/bundle/macos/Northstar.app"
preview_binary="$preview_app/Contents/MacOS/northstar-desktop"

if [[ "$(uname -s)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
  print -u2 "Northstar preview builds require macOS Apple Silicon."
  exit 1
fi

cd "$preview_frontend_root"
npx tauri build --bundles app
/usr/bin/codesign --force --deep --sign - "$preview_app"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$preview_app"

preview_binary_info="$(/usr/bin/file "$preview_binary")"
if [[ "$preview_binary_info" != *"arm64"* ]]; then
  print -u2 "Northstar preview binary is not arm64."
  exit 1
fi

print "Northstar preview ready: $preview_app"
