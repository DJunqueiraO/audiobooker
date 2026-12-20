#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$PROJECT_DIR/build"
PYTHON="${PYTHON:-python}"

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) ;;
  *)
    echo "This script must run on Windows using Git Bash, MSYS2, or Cygwin." >&2
    echo "PyInstaller cannot cross-compile a Windows executable from Linux." >&2
    exit 1
    ;;
esac
if ! "$PYTHON" -c 'import sys; raise SystemExit(sys.platform != "win32")'; then
  echo "A native Windows Python installation is required to build the .exe." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import PyInstaller' >/dev/null 2>&1; then
  echo "PyInstaller is missing. Install it with: $PYTHON -m pip install -r requirements.txt pyinstaller" >&2
  exit 1
fi

mkdir -p "$BUILD_DIR"
BUILD_TMP="$(mktemp -d "${TMPDIR:-/tmp}/text-reader-windows-build.XXXXXX")"
trap 'rm -rf "$BUILD_TMP"' EXIT

DATA_ARGS=(
  --add-data "$PROJECT_DIR/app;app"
  --add-data "$PROJECT_DIR/assets;assets"
  --add-data "$PROJECT_DIR/data;data"
)
if [[ -d "$PROJECT_DIR/voices" ]]; then
  DATA_ARGS+=(--add-data "$PROJECT_DIR/voices;voices")
fi

rm -f "$BUILD_DIR/AudioBooker.exe"
"$PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --windowed \
  --name AudioBooker \
  --icon "$PROJECT_DIR/assets/icon.ico" \
  --distpath "$BUILD_DIR" \
  --workpath "$BUILD_TMP/work" \
  --specpath "$BUILD_TMP" \
  "${DATA_ARGS[@]}" \
  --collect-all webview \
  --collect-all pyttsx3 \
  --collect-all comtypes \
  --hidden-import webview.platforms.edgechromium \
  --hidden-import pythonnet \
  --hidden-import clr \
  --hidden-import clr_loader \
  --hidden-import pyttsx3.drivers.sapi5 \
  --hidden-import comtypes.client \
  --hidden-import pythoncom \
  --hidden-import pywintypes \
  "$PROJECT_DIR/main.py"

if [[ ! -f "$BUILD_DIR/AudioBooker.exe" ]]; then
  echo "PyInstaller did not create $BUILD_DIR/AudioBooker.exe." >&2
  exit 1
fi
printf 'Windows executable created: %s\n' "$BUILD_DIR/AudioBooker.exe"
