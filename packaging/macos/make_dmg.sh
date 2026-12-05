#!/bin/bash
# Wrap dist/CA Doc Sorter.app into a drag-to-Applications DMG.
#   packaging/macos/make_dmg.sh <version> <arch-label>
set -euo pipefail
VERSION="${1:-1.0.0}"
ARCH="${2:-$(uname -m)}"
APP="dist/CA Doc Sorter.app"
OUT="dist/installer/CA-Doc-Sorter-${VERSION}-macOS-${ARCH}.dmg"
[ -d "$APP" ] || { echo "missing $APP - run packaging/build.py first"; exit 1; }

# Ad-hoc signature for the whole bundle (required for Apple Silicon to run it at all).
# Not notarised: the first launch needs System Settings > Privacy & Security > Open Anyway.
codesign --force --deep --sign - "$APP"

STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
mkdir -p dist/installer
rm -f "$OUT"
hdiutil create -volname "CA Doc Sorter" -srcfolder "$STAGE" -ov -format UDZO "$OUT"
rm -rf "$STAGE"
echo "Built $OUT"
