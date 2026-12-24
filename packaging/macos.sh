#!/bin/bash
# Sign Helios.app for Apple's hardened runtime and pack it into a disk image:
#   packaging/macos.sh Helios.app IDENTITY Helios.dmg
# The identity "-" needs no certificate. macOS then stops the first start, but the
# app has to live with the same limits, so every build tests them.
set -euo pipefail
app=$1 identity=$2 image=$3
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

cp "$(dirname "$0")/entitlements.plist" "$work/entitlements.plist"
sign=(codesign --force --options runtime --sign "$identity")
if [ "$identity" = - ]; then
  # Libraries without a certificate have no team in common with the app.
  plutil -insert 'com\.apple\.security\.cs\.disable-library-validation' -bool true "$work/entitlements.plist"
else
  sign+=(--timestamp)
fi
# One name on each line below. In a name of two lines, a tampered build could hide an
# option for codesign that rewrites this script.
[ -z "$(find "$app" -name $'*\n*')" ]
# codesign also writes through a link: none may lead out of the app, or nowhere.
links=$(find "$app" -type l -exec realpath {} + | sed "\|^$(realpath "$app")/|d")
[ -z "$links" ]
# From the inside out: every library and program first, then the app around them.
find "$app/Contents" -type f -print0 | xargs -0 file | grep -v ' (for architecture ' |
  sed -n 's/: *Mach-O.*//p' | tr '\n' '\0' | xargs -0 "${sign[@]}" 2> "$work/log" || { cat "$work/log"; exit 1; }
"${sign[@]}" --entitlements "$work/entitlements.plist" "$app"
codesign --verify --deep --strict "$app"

mkdir "$work/image"
cp -R "$app" "$work/image/"
ln -s /Applications "$work/image/Applications"
# "Resource busy": such a machine may still be scanning the new files.
tries=0
until hdiutil create -volname Helios -srcfolder "$work/image" -format ULMO -ov "$image"; do
  [ $((tries += 1)) -lt 5 ]
  sleep 5
done
if [ "$identity" != - ]; then "${sign[@]}" "$image"; fi
