#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$PROJECT_DIR/build"
if [[ -n "${PYTHON:-}" ]]; then
  BUILD_PYTHON="$PYTHON"
elif [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  BUILD_PYTHON="$PROJECT_DIR/.venv/bin/python"
else
  BUILD_PYTHON="python3"
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "This script must run on Linux." >&2
  exit 1
fi
if ! "$BUILD_PYTHON" -c 'import PyInstaller' >/dev/null 2>&1; then
  echo "PyInstaller is missing. Install it with: $BUILD_PYTHON -m pip install -r requirements.txt pyinstaller" >&2
  exit 1
fi

mkdir -p "$BUILD_DIR"
BUILD_TMP="$(mktemp -d "${TMPDIR:-/tmp}/text-reader-linux-build.XXXXXX")"
trap 'rm -rf "$BUILD_TMP"' EXIT

DATA_ARGS=(
  --add-data "$PROJECT_DIR/app:app"
  --add-data "$PROJECT_DIR/assets:assets"
  --add-data "$PROJECT_DIR/data:data"
)
if [[ -d "$PROJECT_DIR/voices" ]]; then
  DATA_ARGS+=(--add-data "$PROJECT_DIR/voices:voices")
fi

rm -f "$BUILD_DIR/AudioBooker"
"$BUILD_PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --name AudioBooker \
  --distpath "$BUILD_DIR" \
  --workpath "$BUILD_TMP/work" \
  --specpath "$BUILD_TMP" \
  "${DATA_ARGS[@]}" \
  --collect-all webview \
  --collect-all pyttsx3 \
  --hidden-import webview.platforms.qt \
  --hidden-import PyQt6.QtCore \
  --hidden-import PyQt6.QtGui \
  --hidden-import PyQt6.QtWidgets \
  --hidden-import PyQt6.QtWebEngineWidgets \
  "$PROJECT_DIR/main.py"

chmod +x "$BUILD_DIR/AudioBooker"
printf 'Linux executable created: %s\n' "$BUILD_DIR/AudioBooker"
