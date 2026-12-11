#!/bin/bash
# Build a native-architecture, self-contained Mac app from this source folder.
set -euo pipefail
LEAFLINE_SOURCE="$(cd -- "$(dirname -- "$0")" && pwd)"
LEAFLINE_BUILD="${LEAFLINE_BUILD_DIR:-$LEAFLINE_SOURCE/work/build-mac}"
LEAFLINE_OUTPUT="${LEAFLINE_APP_OUTPUT:-$(dirname -- "$LEAFLINE_SOURCE")/Read Elsewhere.app}"
LEAFLINE_PYTHON="${LEAFLINE_BUILD_PYTHON:-$LEAFLINE_SOURCE/.venv/bin/python}"
mkdir -p "$LEAFLINE_BUILD/native" "$LEAFLINE_BUILD/swift-cache"
if [ ! -x "$LEAFLINE_PYTHON" ]; then
  python3 -m venv "$LEAFLINE_SOURCE/.venv"
fi
"$LEAFLINE_PYTHON" -m pip install -r "$LEAFLINE_SOURCE/requirements.txt" 'pyinstaller>=6.22,<7'
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$LEAFLINE_BUILD/swift-cache" "$LEAFLINE_SOURCE/app/ocr.swift" -o "$LEAFLINE_BUILD/native/leafline-ocr"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$LEAFLINE_BUILD/swift-cache" "$LEAFLINE_SOURCE/app/webreader.swift" -o "$LEAFLINE_BUILD/native/leafline-webreader"
export PYINSTALLER_CONFIG_DIR="$LEAFLINE_BUILD/pyinstaller-cache"
"$LEAFLINE_PYTHON" -m PyInstaller --noconfirm --clean --onedir --name leafline-server \
  --distpath "$LEAFLINE_BUILD/dist" --workpath "$LEAFLINE_BUILD/pyinstaller" --specpath "$LEAFLINE_BUILD" \
  --add-data "$LEAFLINE_SOURCE/app/static:static" \
  --add-binary "$LEAFLINE_BUILD/native/leafline-ocr:." \
  --add-binary "$LEAFLINE_BUILD/native/leafline-webreader:." \
  --collect-data trafilatura --collect-data justext --collect-data certifi \
  --collect-data htmldate --collect-data dateparser \
  --hidden-import trafilatura --hidden-import lxml.etree --hidden-import PIL.Image --hidden-import browser_reader \
  "$LEAFLINE_SOURCE/app/server.py"
LEAFLINE_STAGING_PARENT="$(mktemp -d "${TMPDIR:-/tmp}/leafline-build.XXXXXX")"
LEAFLINE_STAGING="$LEAFLINE_STAGING_PARENT/Read Elsewhere.app"
if [ "${LEAFLINE_KEEP_STAGING:-0}" != "1" ]; then
  trap 'rm -rf "$LEAFLINE_STAGING_PARENT"' EXIT
fi
mkdir -p "$LEAFLINE_STAGING/Contents/MacOS" "$LEAFLINE_STAGING/Contents/Resources"
cp -R "$LEAFLINE_BUILD/dist/leafline-server" "$LEAFLINE_STAGING/Contents/Resources/leafline-server"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$LEAFLINE_BUILD/swift-cache" \
  "$LEAFLINE_SOURCE/macos/LeaflineLauncher.swift" -o "$LEAFLINE_STAGING/Contents/MacOS/Leafline"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$LEAFLINE_BUILD/swift-cache" "$LEAFLINE_SOURCE/macos/MakeIcon.swift" -o "$LEAFLINE_BUILD/native/make-icon"
"$LEAFLINE_BUILD/native/make-icon" "$LEAFLINE_BUILD/ReadElsewhere.iconset"
"$LEAFLINE_PYTHON" "$LEAFLINE_SOURCE/macos/make_icns.py" "$LEAFLINE_BUILD/ReadElsewhere.iconset" "$LEAFLINE_STAGING/Contents/Resources/ReadElsewhere.icns"
cat > "$LEAFLINE_STAGING/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>Leafline</string>
<key>CFBundleIdentifier</key><string>local.leafline.reader</string>
<key>CFBundleName</key><string>Read Elsewhere</string>
<key>CFBundleDisplayName</key><string>Read Elsewhere</string>
<key>CFBundleIconFile</key><string>ReadElsewhere</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.3.1</string>
<key>CFBundleVersion</key><string>5</string>
<key>LSMinimumSystemVersion</key><string>11.3</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSAppleEventsUsageDescription</key><string>Read Elsewhere uses your configured Mail account to send reading copies to your Kindle when you request delivery.</string>
<key>NSPrincipalClass</key><string>NSApplication</string>
</dict></plist>
PLIST
"$LEAFLINE_PYTHON" "$LEAFLINE_SOURCE/macos/collect_licenses.py" "$LEAFLINE_STAGING/Contents/Resources" "$LEAFLINE_SOURCE"
/usr/bin/xattr -cr "$LEAFLINE_STAGING"
/usr/bin/xattr -d com.apple.FinderInfo "$LEAFLINE_STAGING" 2>/dev/null || true
/usr/bin/codesign --force --deep --sign - "$LEAFLINE_STAGING"
/usr/bin/codesign --verify --deep --strict "$LEAFLINE_STAGING"
if [ -e "$LEAFLINE_OUTPUT" ]; then
  mv "$LEAFLINE_OUTPUT" "$LEAFLINE_BUILD/Read Elsewhere-previous-$(date +%Y%m%d-%H%M%S).app"
fi
cp -R "$LEAFLINE_STAGING" "$LEAFLINE_OUTPUT"
/usr/bin/ditto -c -k --norsrc --keepParent "$LEAFLINE_STAGING" "$(dirname -- "$LEAFLINE_OUTPUT")/Read Elsewhere-macOS.zip"
printf 'Built %s\n' "$LEAFLINE_OUTPUT"
if [ "${LEAFLINE_KEEP_STAGING:-0}" = "1" ]; then
  printf 'Clean staging app: %s\n' "$LEAFLINE_STAGING"
fi
