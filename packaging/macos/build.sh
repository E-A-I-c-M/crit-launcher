#!/usr/bin/env bash
# Build a native Apple Silicon CritLauncher.app (PyInstaller onedir, windowed) and
# zip it as CritLauncher-macOS-arm64.zip for the in-app updater.
#
#   ./packaging/macos/build.sh
#
# Environment (all optional):
#   CRIT_MAC_RELEASE_TAG    full release tag stamped into Info.plist (default v1.0.0-mac)
#   CRIT_MAC_BUILD_VERSION  CFBundleVersion, a positive integer (default 1; CI uses run_number)
#   PYTHON                  arm64 Python 3.11+ used to create the build venv (default python3)
#   OUT_DIR / WORK_DIR      output and scratch folders (default dist-macos/ and build-macos/)
#
# Everything, including TMPDIR and the pip cache, stays inside WORK_DIR.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${OUT_DIR:-$ROOT/dist-macos}"
WORK="${WORK_DIR:-$ROOT/build-macos}"
PYTHON="${PYTHON:-python3}"
SOURCE_VERSION="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$ROOT/crit_launcher/version.py" | head -1 | tr -d '\r')"
SOURCE_VERSION="${SOURCE_VERSION:-1.0.0}"
TAG="${CRIT_MAC_RELEASE_TAG:-v${SOURCE_VERSION}-mac}"
BUILD_VERSION="${CRIT_MAC_BUILD_VERSION:-1}"
NAME="CritLauncher"
BUNDLE_ID="xyz.critlauncher.crit"
ASSET="CritLauncher-macOS-arm64.zip"
ICON="$ROOT/packaging/macos/crit.icns"
APP="$OUT/$NAME.app"
ZIP="$OUT/$ASSET"

die() { echo "error: $*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || die "build on macOS; PyInstaller cannot cross-build a .app"
[[ "$(uname -m)" == "arm64" ]] || die "build on an Apple Silicon (arm64) Mac, not $(uname -m)"
[[ "$TAG" =~ ^v[0-9]+(\.[0-9]+){0,2}[A-Za-z0-9._-]*$ ]] || die "invalid release tag: $TAG"
[[ "$BUILD_VERSION" =~ ^[1-9][0-9]{0,8}$ ]] || die "CRIT_MAC_BUILD_VERSION must be a positive integer"
[[ -f "$ICON" ]] || die "missing icon $ICON"

# CFBundleShortVersionString must be numeric: v1.0.0-mac -> 1.0.0, v1.9 -> 1.9.0.
SHORT_VERSION="$(printf '%s' "${TAG#v}" | sed -E 's/^([0-9]+(\.[0-9]+){0,2}).*/\1/')"
while [[ "$(tr -cd . <<<"$SHORT_VERSION" | wc -c | tr -d ' ')" -lt 2 ]]; do SHORT_VERSION="$SHORT_VERSION.0"; done

mkdir -p "$OUT" "$WORK/tmp" "$WORK/pip-cache"
export TMPDIR="$WORK/tmp" PIP_CACHE_DIR="$WORK/pip-cache" PIP_DISABLE_PIP_VERSION_CHECK=1
export PYINSTALLER_CONFIG_DIR="$WORK/pyinstaller-config"

echo "==> Python environment"
if [[ ! -x "$WORK/venv/bin/python" ]]; then
    "$PYTHON" -m venv "$WORK/venv"
fi
PY="$WORK/venv/bin/python"
"$PY" - <<'EOF' || die "the build Python must be native arm64 CPython 3.11+"
import platform, sys
assert sys.version_info >= (3, 11), sys.version
assert platform.machine() == "arm64", platform.machine()
EOF
"$PY" -m pip install --quiet --upgrade pip
"$PY" -m pip install --quiet -r "$ROOT/packaging/macos/requirements.txt"

echo "==> PyInstaller ($TAG, $SHORT_VERSION build $BUILD_VERSION)"
rm -rf "$APP" "$ZIP" "$OUT/$NAME"
"$PY" -m PyInstaller --noconfirm --clean --onedir --windowed \
    --name "$NAME" \
    --icon "$ICON" \
    --target-architecture arm64 \
    --osx-bundle-identifier "$BUNDLE_ID" \
    --distpath "$OUT" --workpath "$WORK/pyi-work" --specpath "$WORK" \
    --paths "$ROOT" \
    --add-data "$ROOT/index.html:." \
    --add-data "$ROOT/assets:assets" \
    --hidden-import webview.platforms.cocoa \
    --collect-submodules webview \
    --collect-submodules truststore \
    "$ROOT/crit.py"
# The onedir folder beside the .app is a duplicate; only the bundle ships.
rm -rf "$OUT/$NAME"
[[ -x "$APP/Contents/MacOS/$NAME" ]] || die "PyInstaller did not create $APP/Contents/MacOS/$NAME"

echo "==> Info.plist"
PLIST="$APP/Contents/Info.plist"
"$PY" - "$PLIST" "$TAG" "$SHORT_VERSION" "$BUILD_VERSION" "$NAME" "$BUNDLE_ID" <<'EOF'
import plistlib, sys
path, tag, short, build, name, bundle_id = sys.argv[1:7]
with open(path, "rb") as f:
    info = plistlib.load(f)
info.update({
    "CFBundleName": name,
    "CFBundleDisplayName": "Crit Launcher",
    "CFBundleExecutable": name,
    "CFBundleIdentifier": bundle_id,
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": short,
    "CFBundleVersion": build,
    "CritLauncherReleaseTag": tag,
    "LSMinimumSystemVersion": "11.0",
    "LSRequiresNativeExecution": True,
    "LSArchitecturePriority": ["arm64"],
    "NSHighResolutionCapable": True,
})
with open(path, "wb") as f:
    plistlib.dump(info, f)
EOF
/usr/bin/plutil -lint "$PLIST"
"$PY" - "$APP/Contents/Resources/crit_launcher_build.json" "$TAG" "$SHORT_VERSION" "$BUILD_VERSION" "$ASSET" <<'EOF'
import json, sys
path, tag, short, build, asset = sys.argv[1:6]
with open(path, "w", encoding="utf-8") as f:
    json.dump({"release_tag": tag, "short_version": short, "build_version": build,
               "asset": asset, "architecture": "arm64"}, f, indent=2)
    f.write("\n")
EOF

echo "==> Ad hoc signature"
# Re-sign after editing Info.plist; the bundle seal covers it.
/usr/bin/xattr -cr "$APP"
/usr/bin/codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$APP"
/usr/bin/codesign --verify --deep --strict --verbose=2 "$APP"
/usr/bin/lipo -archs "$APP/Contents/MacOS/$NAME" | grep -qw arm64 || die "main executable is not arm64"

echo "==> $ASSET"
# --keepParent puts CritLauncher.app/ at the zip root. No --sequesterRsrc (no __MACOSX), and
# --norsrc/--noextattr keep AppleDouble ._ files out; the code signature lives in regular files.
(cd "$OUT" && /usr/bin/ditto -c -k --keepParent --norsrc --noextattr "$NAME.app" "$ASSET")
"$PY" "$ROOT/packaging/macos/check_zip.py" "$ZIP" "$NAME"

echo "==> Done: $APP and $ZIP"
