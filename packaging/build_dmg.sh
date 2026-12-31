#!/bin/bash
# Builds dist/GUBBINS-<version>.dmg: a disk image holding GUBBINS.app, a small app that
# opens GUBBINS in Terminal (installing it first if needed).
#
#   packaging/build_dmg.sh
#
# Settings (environment variables):
#   GUBBINS_SIGN_IDENTITY   signing identity. Default: the first "Developer ID Application"
#                           identity in the keychain, or "-" (ad-hoc) if there is none.
#   GUBBINS_NOTARY_PROFILE  a notarytool keychain profile. When set, the app and the disk
#                           image are notarised and stapled; when not, that is skipped.
#
# Only a Developer ID build that has been notarised opens without a warning on another Mac.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"

VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' GUBBINS.py)"
[ -n "$VERSION" ] || { echo "build  no VERSION found in GUBBINS.py" >&2; exit 1; }

IDENTITY="${GUBBINS_SIGN_IDENTITY-}"
if [ -z "$IDENTITY" ]; then
  IDENTITY="$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"$/\1/p' | head -1)"
  [ -n "$IDENTITY" ] || IDENTITY="-"
fi
PROFILE="${GUBBINS_NOTARY_PROFILE-}"
if [ -n "$PROFILE" ] && [ "$IDENTITY" = "-" ]; then
  echo "build  an ad-hoc signature cannot be notarised; unset GUBBINS_NOTARY_PROFILE" >&2; exit 1
fi

# Everything is assembled and signed in a temporary folder: cloud-synced folders add file
# attributes that break code signatures.
WORK="$(mktemp -d "${TMPDIR:-/tmp}/gubbins-build.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
APP="$WORK/stage/GUBBINS.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "build  GUBBINS $VERSION, signing as: $IDENTITY"
cc -O2 -arch arm64 -arch x86_64 -mmacosx-version-min=12.0 -o "$APP/Contents/MacOS/GUBBINS" packaging/launcher.c
cp packaging/launch.sh install.sh "$APP/Contents/Resources/"
if [ -f packaging/GUBBINS.icns ]; then cp packaging/GUBBINS.icns "$APP/Contents/Resources/"; fi
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>GUBBINS</string>
  <key>CFBundleDisplayName</key><string>GUBBINS</string>
  <key>CFBundleIdentifier</key><string>com.marcdeller.gubbins.launcher</string>
  <key>CFBundleExecutable</key><string>GUBBINS</string>
  <key>CFBundleIconFile</key><string>GUBBINS</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
plutil -lint "$APP/Contents/Info.plist" >/dev/null
xattr -cr "$APP"

if [ "$IDENTITY" = "-" ]; then
  codesign --force --sign - "$APP"
else
  codesign --force --options runtime --timestamp --sign "$IDENTITY" "$APP"
fi
codesign --verify --strict --deep "$APP"

notarise() {   # $1 = file to submit
  xcrun notarytool submit "$1" --keychain-profile "$PROFILE" --wait | tee "$WORK/notary.log"
  grep -q "status: Accepted" "$WORK/notary.log" || { echo "build  notarisation was not accepted" >&2; exit 1; }
}

if [ -n "$PROFILE" ]; then
  echo "build  notarising the app"
  /usr/bin/ditto -c -k --keepParent "$APP" "$WORK/app.zip"
  notarise "$WORK/app.zip"
  xcrun stapler staple "$APP" >/dev/null
  xcrun stapler validate "$APP" >/dev/null
fi

ln -s /Applications "$WORK/stage/Applications"
DMG="$WORK/GUBBINS-$VERSION.dmg"
hdiutil create -quiet -volname "GUBBINS" -srcfolder "$WORK/stage" -fs HFS+ -format UDZO -ov "$DMG"

if [ "$IDENTITY" != "-" ]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
fi
if [ -n "$PROFILE" ]; then
  echo "build  notarising the disk image"
  notarise "$DMG"
  xcrun stapler staple "$DMG" >/dev/null
  xcrun stapler validate "$DMG" >/dev/null
  # Gatekeeper's own verdict on the two things a user opens.
  spctl -a -vvv -t open --context context:primary-signature "$DMG" 2>&1 | grep -q "source=Notarized Developer ID" \
    || { echo "build  Gatekeeper does not accept the disk image" >&2; exit 1; }
  spctl -a -vvv -t exec "$APP" 2>&1 | grep -q "source=Notarized Developer ID" \
    || { echo "build  Gatekeeper does not accept the app" >&2; exit 1; }
  echo "build  notarised, stapled and accepted by Gatekeeper"
else
  echo "build  NOT notarised: other Macs will warn before opening this"
fi

mkdir -p "$ROOT/dist"
cp "$DMG" "$ROOT/dist/"
echo "build  wrote dist/GUBBINS-$VERSION.dmg"
