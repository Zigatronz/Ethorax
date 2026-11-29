#!/usr/bin/env bash
set -euo pipefail

# Resolve script directory (handles symlinks) and switch to project root for relative paths
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
    TARGET_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ "$SOURCE" != /* ]] && SOURCE="$TARGET_DIR/$SOURCE"
done
DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

VENV_DIR=".venv"
VENV_PY=".venv/bin/python"
CORE_REQ="core/requirements.txt"
HASH_FILE=".venv/.req_hash"
DESKTOP_FILE="Ethorax.desktop"
FORCE_SYNC=0

if [ "${1:-}" = "--force" ] || [ "${1:-}" = "-f" ]; then
    FORCE_SYNC=1
fi

pause_and_exit() {
    local code="${1:-0}"
    echo ""
    if [ -t 0 ]; then
        read -r -p "Press Enter to exit this terminal..." _
    fi
    exit "$code"
}

echo ""
echo "=================================================="
echo "  Ethorax Setup (Linux)"
echo "=================================================="
echo ""

echo "[1/4] Checking Python 3 installation..."
if ! command -v python3 >/dev/null 2>&1; then
    echo "[ERROR] python3 is not installed. Please install Python 3.10+ and retry." >&2
    pause_and_exit 1
fi

echo "[2/4] Preparing local virtual environment (.venv)..."
NEED_VENV=0
if [ ! -x "$VENV_PY" ]; then
    NEED_VENV=1
elif ! "$VENV_PY" -c "import sys, pip" >/dev/null 2>&1; then
    NEED_VENV=1
fi

if [ "$NEED_VENV" -eq 1 ]; then
    echo "      Creating .venv..."
    rm -rf "$VENV_DIR"
    if ! python3 -m venv "$VENV_DIR"; then
        echo "[ERROR] Failed to create virtual environment." >&2
        echo "        On Debian/Ubuntu, install venv support with: sudo apt install python3-venv" >&2
        pause_and_exit 1
    fi
    rm -f "$HASH_FILE"
else
    echo "      Existing .venv is healthy."
fi

echo "[3/4] Checking core and extension dependencies..."
CURRENT_HASH="$("$VENV_PY" -c "import hashlib, pathlib; h=hashlib.sha256(); files=[p for p in [pathlib.Path('core/requirements.txt')]+sorted(pathlib.Path('extensions').glob('*/requirements.txt')) if p.is_file()]; [h.update((p.as_posix()+'\n').encode('utf-8')+p.read_bytes()+b'\n') for p in files]; print(h.hexdigest())")"

SAVED_HASH=""
if [ -f "$HASH_FILE" ]; then
    SAVED_HASH="$(tr -d '\r\n' < "$HASH_FILE" 2>/dev/null || true)"
fi

ALL_OK=1
if [ "$FORCE_SYNC" -eq 0 ] && [ "$CURRENT_HASH" = "$SAVED_HASH" ]; then
    echo "      Dependencies are already up to date. (Tip: run with --force to reinstall)"
else
    echo "      Updating pip..."
    "$VENV_PY" -m pip install --upgrade pip

    if [ -f "$CORE_REQ" ]; then
        echo "      Installing core dependencies ($CORE_REQ)..."
        if ! "$VENV_PY" -m pip install -r "$CORE_REQ"; then
            echo "[ERROR] Core dependency installation failed." >&2
            pause_and_exit 1
        fi
    else
        echo "[WARN] $CORE_REQ not found."
    fi

    shopt -s nullglob
    for ext_req in extensions/*/requirements.txt; do
        echo "      Installing extension dependencies ($ext_req)..."
        if ! "$VENV_PY" -m pip install -r "$ext_req"; then
            echo "[WARN] Failed installing $ext_req" >&2
            ALL_OK=0
        fi
    done
    shopt -u nullglob

    if [ "$ALL_OK" -eq 1 ]; then
        printf '%s\n' "$CURRENT_HASH" > "$HASH_FILE"
    fi
fi

echo "[4/4] Generating $DESKTOP_FILE shortcut..."
cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Ethorax
Comment=Ethorax AI Command Overlay
Exec="$DIR/.venv/bin/python" "$DIR/core/app.py"
Path=$DIR
Icon=$DIR/core/source/ethorax_logo.svg
Terminal=false
Categories=Utility;
EOF

chmod +x "$DESKTOP_FILE"
if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_FILE" metadata::trusted true 2>/dev/null || true
fi
echo "      Created $DESKTOP_FILE in the Ethorax folder."

echo ""
echo "=================================================="
if [ "$ALL_OK" -eq 1 ]; then
    echo "  Setup successfully completed!"
    echo "  You can now run Ethorax using the Ethorax.desktop shortcut."
else
    echo "  Setup finished with warnings."
    echo "  Please review the messages above and re-run ./setup_linux.sh if needed."
fi
echo "=================================================="
pause_and_exit 0
