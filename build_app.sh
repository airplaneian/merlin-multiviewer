#!/bin/bash
# Builds MERLIN.app. Pass --install to also copy it to /Applications.
# Re-run this whenever YouTube playback breaks: it picks up the latest yt-dlp.
set -euo pipefail
cd "$(dirname "$0")"

# Outside ~/Documents: iCloud Drive syncing adds file attributes that codesign rejects
BUILD="$HOME/Library/Caches/merlin-build"
VENV=$BUILD/venv
APP=$BUILD/dist/MERLIN.app

mkdir -p "$BUILD"
uv venv --quiet --allow-existing --python 3.13 "$VENV"
uv export --quiet --script multiviewer.py --no-hashes --upgrade > "$BUILD/requirements.txt"
uv pip install --quiet --python "$VENV" --upgrade -r "$BUILD/requirements.txt" pyinstaller

"$VENV/bin/python" packaging/make_icon.py "$BUILD/MERLIN.icns"

"$VENV/bin/pyinstaller" --noconfirm --clean --log-level WARN \
    --windowed \
    --name MERLIN \
    --icon "$BUILD/MERLIN.icns" \
    --osx-bundle-identifier local.merlin.multiviewer \
    --collect-data yt_dlp_ejs \
    --workpath "$BUILD/pyinstaller" \
    --distpath "$BUILD/dist" \
    --specpath "$BUILD" \
    "$PWD/multiviewer.py"

PLIST=$APP/Contents/Info.plist
plutil -replace NSLocalNetworkUsageDescription -string \
    "MERLIN finds HDHomeRun tuners and plays streams from cameras and other devices on your network." "$PLIST"
plutil -replace NSHighResolutionCapable -bool true "$PLIST"
plutil -replace CFBundleShortVersionString -string "2.0" "$PLIST"
codesign --force --deep --sign - "$APP"

echo "Built $APP"

if [[ "${1:-}" == "--install" ]]; then
    pkill -x MERLIN || true
    rm -rf /Applications/MERLIN.app
    ditto "$APP" /Applications/MERLIN.app
    echo "Installed /Applications/MERLIN.app"
fi
