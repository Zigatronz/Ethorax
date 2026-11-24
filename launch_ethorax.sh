#!/usr/bin/env bash
set -euo pipefail

# Resolve real script directory even if launched via symlink
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
    TARGET_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ "$SOURCE" != /* ]] && SOURCE="$TARGET_DIR/$SOURCE"
done
DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

VENV_DIR="$DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"
REQ_FILE="$DIR/requirements.txt"
HASH_FILE="$VENV_DIR/.req_hash"
APP_ENTRY="$DIR/Ethorax.pyw"

# Verify Python 3 is available on the system
if ! command -v python3 >/dev/null 2>&1; then
    echo "[Ethorax] Error: python3 is not installed. Please install Python 3.10+ and retry." >&2
    exit 1
fi

# 1 & 2. Check if venv exists and is healthy; auto-create if missing or incomplete
if [ ! -x "$VENV_PYTHON" ] || [ ! -x "$VENV_PIP" ]; then
    echo "[Ethorax] Virtual environment not found or incomplete. Setting up $VENV_DIR..."
    rm -rf "$VENV_DIR"
    if ! python3 -m venv "$VENV_DIR"; then
        echo "[Ethorax] Error: Failed to create virtual environment." >&2
        echo "[Ethorax] On Debian/Ubuntu, install venv support with: sudo apt install python3-venv" >&2
        exit 1
    fi
    rm -f "$HASH_FILE"
fi

# 3. Install or sync requirements inside the venv whenever requirements.txt changes
if [ -f "$REQ_FILE" ]; then
    if command -v sha256sum >/dev/null 2>&1; then
        CURRENT_HASH="$(sha256sum "$REQ_FILE" | awk '{print $1}')"
    elif command -v shasum >/dev/null 2>&1; then
        CURRENT_HASH="$(shasum -a 256 "$REQ_FILE" | awk '{print $1}')"
    else
        CURRENT_HASH="$(cksum "$REQ_FILE" | awk '{print $1 ":" $2}')"
    fi

    SAVED_HASH=""
    if [ -f "$HASH_FILE" ]; then
        SAVED_HASH="$(cat "$HASH_FILE" 2>/dev/null || true)"
    fi

    if [ "$CURRENT_HASH" != "$SAVED_HASH" ]; then
        echo "[Ethorax] Installing/updating Python dependencies in $VENV_DIR..."
        "$VENV_PYTHON" -m pip install --upgrade pip
        "$VENV_PYTHON" -m pip install -r "$REQ_FILE"
        printf '%s\n' "$CURRENT_HASH" > "$HASH_FILE"
    fi
else
    echo "[Ethorax] Warning: requirements.txt not found at $REQ_FILE; skipping dependency install."
fi

# 4. Run Ethorax.pyw using the virtual environment's Python interpreter
if [ ! -f "$APP_ENTRY" ]; then
    echo "[Ethorax] Error: Entrypoint not found at $APP_ENTRY" >&2
    exit 1
fi

exec "$VENV_PYTHON" "$APP_ENTRY" "$@"
