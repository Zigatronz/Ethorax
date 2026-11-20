from __future__ import annotations
import platform
import sys


def main() -> None:
    # Outputs current Python runtime and OS platform information
    py_ver: str = sys.version.split()[0]
    os_name: str = platform.system()
    print(f"External Script Output from Python {py_ver} on {os_name}")


if __name__ == "__main__":
    main()
