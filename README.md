# Ethorax

**Ethorax** is a local-first, low-VRAM desktop AI productivity framework and command overlay launcher built with **Python 3.11+**, **PySide6**, and **Ollama**.

---

## Key Capabilities

- **3-Stage Global Hotkey Workflow (`Alt+Space`)**:
  1. Press once for the **Prompt Overlay** quick launcher (fuzzy search + ranked zero-argument actions).
  2. Press twice to open the **3-Pane Chat UI** (sessions sidebar, rich chat transcript & controls, live tool candidates & Mesh peer selector).
  3. Press a third time to hide cleanly back to the desktop.
- **Thinking Effort Tiers (`off`, `low`, `medium`, `high`, `xhigh`)**:
  - Right-click the **Run** button in Chat UI to select reasoning effort, configurable in **Settings -> AI & Ollama**.
  - Simulates deeper reasoning on compact local models such as `qwen3:8b` (8 GB VRAM) using bounded `num_ctx=4096` stateful LLM cycles instead of single oversized prompts.
- **Rich Chat UX**:
  - **Code Attachments & Collapsible Snippets**: Drag-and-drop, paste (`Ctrl+V`), or attach `.py`, `.js`, `.html`, `.css`, `.cs`, `.txt`, `.log`, and config files; LLM code blocks render with Copy, Expand, and Collapse controls (defaulting to the first 5 lines visible).
  - **Inline Mermaid Diagrams**: Automatic regex repair (`fix_mermaid_blocks`) for common `qwen3:8b` Mermaid mistakes, rendered to SVG via `mmdc` / `mermaidx` inside `QGraphicsSvgItem`.
  - **Inline Images & Zoom Lightbox**: Assistant images render inline inside message bubbles; clicking opens an interactive lightbox with wheel zoom and Left/Right navigation across session images.
  - **Expandable AI Steps**: Tool inputs/outputs expand in full, while older turns are compressed automatically when context approaches budget.
- **Workspace RAD Mode**:
  - Enable **Workspace** from the chat `+` menu to run a non-blocking Automated SDLC Rapid Application Development loop inside `.local_agent/` (`tree.txt` -> `master_plan.md` -> atomic `task_XX_<module>.md` specs -> exact-context `SEARCH`/`REPLACE` patches with `count == 1` validation -> `py_compile` verification -> SearXNG failure recovery -> `final_report.md`).
- **Core Task Engine, Process Guard & Memory Engine**:
  - Near zero-idle-CPU OS-event folder watchdogs, calendar/interval/once tasks, interactive conditional flows), and automatic long-term memory compaction (`userdata/memory/`).
- **Encrypted Peer-to-Peer Mesh**:
  - Zero-broker LAN & Tailscale discovery using X25519 + AES-128-GCM encrypted RPC, configurable timeouts for slower CPU peers, and full Remote mode `+` menu attachments (code, images, PDFs, Web Search, Deep Research, Thinking Effort).
- **Dynamic Extension Architecture**:
  - Drop-in `extensions/<ext_id>/` plugins with manifest-driven Tier-0 keyword routing and SLM tool filtering, hot-reloading watcher, and Prompt Overlay integration.

---

## Quick Start

### Prerequisites

- **Python 3.11+** installed and accessible from your terminal (`python3` on Linux; `py` or `python` on Windows).

- **Linux (`venv` package):** On Debian/Ubuntu-based systems, ensure `python3-venv` is installed:

  ```bash
  sudo apt update && sudo apt install -y python3-venv
  ```

---

### Installation & Setup

#### Linux (Ubuntu / Debian-based)

1. Open a terminal in the project root directory.

2. Make the setup script executable and run it:

   ```bash
   chmod +x setup_linux.sh./setup_linux.sh
   ```

3. Once finished, launch the application using the generated **`Ethorax.desktop`** shortcut in the project folder.

#### Windows

1. Navigate to the project root folder in File Explorer (or open Command Prompt / PowerShell).

2. Double-click **`setup_windows.bat`** or run it from your terminal:

   ```powershell
   setup_windows.bat
   ```

3. Once finished, launch the application using the generated **`Ethorax.lnk`** shortcut in the project folder.

---

### Updating Dependencies

Both setup scripts automatically track changes to `core/requirements.txt` and `extensions/*/requirements.txt` via SHA-256 hashing and skip reinstalling if nothing has changed.

To force a full dependency reinstall at any time, run the setup script with the `--force` (or `-f`) flag:

bash

```
# Linux./setup_linux.sh --force# Windowssetup_windows.bat --force
```
