#!/bin/zsh
set -euo pipefail

icon_project_root="${0:A:h:h}"
icon_source="$icon_project_root/frontend/public/favicon.svg"
icon_target="$icon_project_root/frontend/src-tauri/icons"
icon_work="$(mktemp -d /private/tmp/northstar-icons.XXXXXX)"
trap 'rm -rf "$icon_work"' EXIT

mkdir -p "$icon_target" "$icon_work/Northstar.iconset"
/usr/bin/qlmanage -t -s 1024 -o "$icon_work" "$icon_source" >/dev/null
icon_base="$icon_work/favicon.svg.png"
for specification in "16:16x16" "32:16x16@2x" "32:32x32" "64:32x32@2x" "128:128x128" "256:128x128@2x" "256:256x256" "512:256x256@2x" "512:512x512" "1024:512x512@2x"; do
  size="${specification%%:*}"
  name="${specification#*:}"
  /usr/bin/sips -z "$size" "$size" "$icon_base" --out "$icon_work/Northstar.iconset/icon_${name}.png" >/dev/null
done
/usr/bin/iconutil -c icns "$icon_work/Northstar.iconset" -o "$icon_target/icon.icns"
/usr/bin/sips -z 32 32 "$icon_base" --out "$icon_target/32x32.png" >/dev/null
/usr/bin/sips -z 128 128 "$icon_base" --out "$icon_target/128x128.png" >/dev/null
/usr/bin/sips -z 256 256 "$icon_base" --out "$icon_target/128x128@2x.png" >/dev/null
