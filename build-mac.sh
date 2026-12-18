#!/bin/bash
# Build a native-architecture, self-contained Mac app from this source folder.
set -euo pipefail
if [[ "$(uname -m)" != arm64 ]]; then
  echo "Apple Silicon required. On Intel Macs, use https://read-elsewhere.vercel.app/" >&2
  exit 1
fi
READELSEWHERE_SOURCE="$(cd -- "$(dirname -- "$0")" && pwd)"
READELSEWHERE_BUILD="${READELSEWHERE_BUILD_DIR:-$READELSEWHERE_SOURCE/work/build-mac}"
READELSEWHERE_OUTPUT="${READELSEWHERE_APP_OUTPUT:-$(dirname -- "$READELSEWHERE_SOURCE")/Read Elsewhere.app}"
READELSEWHERE_PYTHON="${READELSEWHERE_BUILD_PYTHON:-$READELSEWHERE_SOURCE/.venv/bin/python}"
mkdir -p "$READELSEWHERE_BUILD/native" "$READELSEWHERE_BUILD/swift-cache"
if [ ! -x "$READELSEWHERE_PYTHON" ]; then
  python3 -m venv "$READELSEWHERE_SOURCE/.venv"
fi
"$READELSEWHERE_PYTHON" -m pip install -r "$READELSEWHERE_SOURCE/requirements.txt" 'pyinstaller>=6.22,<7'
"$READELSEWHERE_PYTHON" "$READELSEWHERE_SOURCE/macos/fetch_sparkle.py" "$READELSEWHERE_BUILD/sparkle"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$READELSEWHERE_BUILD/swift-cache" "$READELSEWHERE_SOURCE/app/ocr.swift" -o "$READELSEWHERE_BUILD/native/readelsewhere-ocr"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$READELSEWHERE_BUILD/swift-cache" "$READELSEWHERE_SOURCE/app/webreader.swift" -o "$READELSEWHERE_BUILD/native/readelsewhere-webreader"
export PYINSTALLER_CONFIG_DIR="$READELSEWHERE_BUILD/pyinstaller-cache"
"$READELSEWHERE_PYTHON" -m PyInstaller --noconfirm --clean --onedir --name readelsewhere-server \
  --distpath "$READELSEWHERE_BUILD/dist" --workpath "$READELSEWHERE_BUILD/pyinstaller" --specpath "$READELSEWHERE_BUILD" \
  --add-data "$READELSEWHERE_SOURCE/app/static:static" \
  --add-binary "$READELSEWHERE_BUILD/native/readelsewhere-ocr:." \
  --add-binary "$READELSEWHERE_BUILD/native/readelsewhere-webreader:." \
  --collect-data trafilatura --collect-data justext --collect-data certifi \
  --collect-data htmldate --collect-data dateparser \
  --collect-submodules encodings --collect-submodules markdown.extensions --collect-data mammoth \
  --hidden-import trafilatura --hidden-import lxml.etree --hidden-import PIL.Image --hidden-import browser_reader \
  "$READELSEWHERE_SOURCE/app/server.py"
READELSEWHERE_STAGING_PARENT="$(mktemp -d "${TMPDIR:-/tmp}/readelsewhere-build.XXXXXX")"
READELSEWHERE_STAGING="$READELSEWHERE_STAGING_PARENT/Read Elsewhere.app"
if [ "${READELSEWHERE_KEEP_STAGING:-0}" != "1" ]; then
  trap 'rm -rf "$READELSEWHERE_STAGING_PARENT"' EXIT
fi
mkdir -p "$READELSEWHERE_STAGING/Contents/MacOS" "$READELSEWHERE_STAGING/Contents/Resources"
cp -R "$READELSEWHERE_BUILD/dist/readelsewhere-server" "$READELSEWHERE_STAGING/Contents/Resources/readelsewhere-server"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$READELSEWHERE_BUILD/swift-cache" \
  -F "$READELSEWHERE_BUILD/sparkle" -framework Sparkle -Xlinker -rpath -Xlinker @executable_path/../Frameworks \
  "$READELSEWHERE_SOURCE/macos/ReadElsewhereLauncher.swift" -o "$READELSEWHERE_STAGING/Contents/MacOS/readelsewhere"
/usr/bin/xcrun swiftc -O -target "$(uname -m)-apple-macosx11.3" -module-cache-path "$READELSEWHERE_BUILD/swift-cache" "$READELSEWHERE_SOURCE/macos/MakeIcon.swift" -o "$READELSEWHERE_BUILD/native/make-icon"
"$READELSEWHERE_BUILD/native/make-icon" "$READELSEWHERE_BUILD/ReadElsewhere.iconset" "$READELSEWHERE_SOURCE/macos/AppIcon.png"
"$READELSEWHERE_PYTHON" "$READELSEWHERE_SOURCE/macos/make_icns.py" "$READELSEWHERE_BUILD/ReadElsewhere.iconset" "$READELSEWHERE_STAGING/Contents/Resources/ReadElsewhere.icns"
cat > "$READELSEWHERE_STAGING/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>readelsewhere</string>
<key>CFBundleIdentifier</key><string>local.readelsewhere.reader</string>
<key>CFBundleName</key><string>Read Elsewhere</string>
<key>CFBundleDisplayName</key><string>Read Elsewhere</string>
<key>CFBundleIconFile</key><string>ReadElsewhere</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.3.5</string>
<key>CFBundleVersion</key><string>9</string>
<key>LSMinimumSystemVersion</key><string>11.3</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSAppleEventsUsageDescription</key><string>Read Elsewhere uses your configured Mail account to send reading copies to your Kindle when you request delivery.</string>
<key>NSPrincipalClass</key><string>NSApplication</string>
</dict></plist>
PLIST
mkdir -p "$READELSEWHERE_STAGING/Contents/Frameworks"
cp -R "$READELSEWHERE_BUILD/sparkle/Sparkle.framework" "$READELSEWHERE_STAGING/Contents/Frameworks/"
"$READELSEWHERE_PYTHON" "$READELSEWHERE_SOURCE/macos/configure_updates.py" "$READELSEWHERE_STAGING/Contents/Info.plist" "$(uname -m)"
"$READELSEWHERE_PYTHON" "$READELSEWHERE_SOURCE/macos/collect_licenses.py" "$READELSEWHERE_STAGING/Contents/Resources" "$READELSEWHERE_SOURCE"
cp "$READELSEWHERE_BUILD/sparkle/LICENSE" "$READELSEWHERE_STAGING/Contents/Resources/Licenses/Sparkle-LICENSE.txt"
/usr/bin/xattr -cr "$READELSEWHERE_STAGING"
/usr/bin/xattr -d com.apple.FinderInfo "$READELSEWHERE_STAGING" 2>/dev/null || true
/usr/bin/codesign --force --deep --sign - "$READELSEWHERE_STAGING"
/usr/bin/codesign --verify --deep --strict "$READELSEWHERE_STAGING"
if [ -e "$READELSEWHERE_OUTPUT" ]; then
  mv "$READELSEWHERE_OUTPUT" "$READELSEWHERE_BUILD/Read Elsewhere-previous-$(date +%Y%m%d-%H%M%S).app"
fi
cp -R "$READELSEWHERE_STAGING" "$READELSEWHERE_OUTPUT"
/usr/bin/ditto -c -k --norsrc --keepParent "$READELSEWHERE_STAGING" "$(dirname -- "$READELSEWHERE_OUTPUT")/Read Elsewhere-macOS.zip"
printf 'Built %s\n' "$READELSEWHERE_OUTPUT"
if [ "${READELSEWHERE_KEEP_STAGING:-0}" = "1" ]; then
  printf 'Clean staging app: %s\n' "$READELSEWHERE_STAGING"
fi
