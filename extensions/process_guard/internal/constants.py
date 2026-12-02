from __future__ import annotations

from typing import Set

EXT_ID: str = "process_guard"
EXT_NAME: str = "Process Guard"
POLL_INTERVAL_SECONDS: float = 3.0
ACTION_COOLDOWN_SECONDS: float = 60.0
MAX_HISTORY_ENTRIES: int = 500

PROTECTED_PROCESS_NAMES: Set[str] = {
    "system",
    "system idle process",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "dwm.exe",
    "explorer.exe",
    "python.exe",
    "pythonw.exe",
    "python",
    "python3",
    "ollama.exe",
    "ollama",
    "systemd",
    "sshd",
    "tailscaled",
    "tailscale-ipn.exe",
}
