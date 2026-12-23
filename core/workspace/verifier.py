from __future__ import annotations
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def verify_workspace_file(
    target_file: Path,
    workspace_dir: Optional[Path] = None,
    custom_command: str = "",
    timeout_sec: float = 20.0,
) -> Dict[str, Any]:
    # Runs deterministic syntax/import verification immediately after every file edit
    resolved: Path = Path(target_file).resolve()
    cwd: Path = Path(workspace_dir).resolve() if workspace_dir is not None else resolved.parent

    if not resolved.is_file():
        return {
            "ok": False,
            "command": "exists_check",
            "output": f"Target file missing after edit: {resolved}",
        }

    if custom_command.strip():
        try:
            args = shlex.split(custom_command.strip(), posix=True)
            proc = subprocess.run(
                args,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            out_txt: str = (proc.stdout + "\n" + proc.stderr).strip()
            return {
                "ok": proc.returncode == 0,
                "command": custom_command.strip(),
                "output": out_txt or ("Verification passed (exit code 0)." if proc.returncode == 0 else f"Failed with exit code {proc.returncode}"),
            }
        except Exception as exc:
            return {"ok": False, "command": custom_command.strip(), "output": str(exc)}

    suffix: str = resolved.suffix.lower()
    if suffix == ".py":
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "py_compile", str(resolved)],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            combined: str = (proc.stdout + "\n" + proc.stderr).strip()
            return {
                "ok": proc.returncode == 0,
                "command": f"python -m py_compile {resolved.name}",
                "output": combined or ("py_compile passed cleanly." if proc.returncode == 0 else f"py_compile failed (code {proc.returncode})"),
            }
        except Exception as exc:
            return {"ok": False, "command": "py_compile", "output": str(exc)}

    if suffix == ".json":
        try:
            json.loads(resolved.read_text(encoding="utf-8"))
            return {
                "ok": True,
                "command": f"json.loads {resolved.name}",
                "output": "Valid JSON syntax.",
            }
        except Exception as exc:
            return {"ok": False, "command": f"json.loads {resolved.name}", "output": str(exc)}

    return {
        "ok": True,
        "command": "non_python_saved",
        "output": f"Saved '{resolved.name}' ({resolved.stat().st_size} bytes).",
    }
