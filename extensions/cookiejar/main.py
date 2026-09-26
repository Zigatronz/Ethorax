import os
import json
from typing import Dict, Any

# Resolve absolute storage path inside userdata directory
ROOT_DIR: str = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
COOKIE_FILE: str = os.path.join(ROOT_DIR, "userdata", "cookiejar.json")


def read_jar() -> Dict[str, Any]:
    # Reads persisted cookie count from disk
    if not os.path.exists(COOKIE_FILE):
        return {"count": 0}
    try:
        with open(COOKIE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"count": 0}


def write_jar(data: Dict[str, Any]) -> None:
    # Writes cookie count to JSON storage
    os.makedirs(os.path.dirname(COOKIE_FILE), exist_ok=True)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def add_cookie(amount: int = 1) -> str:
    # Adds requested amount of cookies to storage
    data = read_jar()
    data["count"] = data.get("count", 0) + amount
    write_jar(data)
    return f"Added {amount} cookie(s) to the jar! Total cookies: {data['count']}."


def check_cookies() -> str:
    # Retrieves current cookie balance
    data = read_jar()
    count = data.get("count", 0)
    return f"The cookie jar currently contains {count} cookie(s)."


def open_cookie_gui() -> str:
    # Displays standalone PySide6 GUI window for cookiejar
    from extensions.cookiejar.gui import show_cookie_window
    show_cookie_window()
    return "Opened Cookie Jar GUI interface."