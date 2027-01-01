<img src="core/source/ethorax_wordmark_logo.svg" alt="Ethorax wordmark" height="48" />

Your local, private AI assistant and extensible automation hub for repetitive desktop workflows.

![Ethorax Chat UI](core/source/chat_ui.png)

---

## Why Ethorax Exists

Modern desktop workflows are still full of repetitive friction—juggling disconnected scripts, repeating manual system tasks, and bouncing between tools that never talk to each other. 

Ethorax started as an AutoHotkey automation project called **Ether**, built to unify everyday scripts. When single-threaded limitations held it back, it was rebuilt in Python as **Ethorax**—a blend of **Etho** (from *Ether* / automation) and **Thorax** (the central structural core that houses and powers everything). It exists to turn scattered, single-purpose scripts into one cohesive hub powered by local AI and modular extensions.

---

## What You Get

* **Local, private AI companion:** Runs through your own local models with no cloud filtering, keeping your data on your own storage.
* **Modular extensions by category:** Keep your tools organized instead of juggling loose scripts—from everyday utilities and media tools to launchers and bots.
* **AI-friendly extension building:** Don't see a tool you need? Feed the included Markdown guide to Gemini, ChatGPT, or similar AI assistants to generate custom extensions without starting from scratch.
* **Cross-PC control over LAN:** Pair other machines on your local network to trigger commands, tools, or notifications from one chat interface.
* **Dynamic 3-color theming:** Set three seed colors (**Primary**, **Secondary**, **Neutral**) and the UI automatically generates accessible color ramps and tokens across the app.

*Best suited for power users and tinkerers who already run local AI and want to automate repetitive desktop workflows.*

### Preview

| Prompt Overlay | Extensions |Theme System |
| :---: | :---: | :---: |
| ![Prompt Overlay](core/source/prompt_overlay.jpg) | ![Extension Settings](core/source/settings_extensions.jpg) | ![Theme Settings](core/source/settings_theme.jpg) |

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

### Updating Dependencies

Both setup scripts automatically track changes to `core/requirements.txt` and `extensions/*/requirements.txt` via SHA-256 hashing and skip reinstalling if nothing has changed.

To force a full dependency reinstall at any time, run the setup script with the `--force` (or `-f`) flag:

bash

```
# Linux./setup_linux.sh --force# Windowssetup_windows.bat --force
```

---

## Project Status

Ethorax is in **active, solo development** and used as a daily driver—no critical flaws encountered so far, though internals and extensions are still evolving.

* **Platform notes:** Tested on **Windows 10** and **KDE Neon**. KDE Neon currently feels noticeably snappier; Windows 10 has minor UI/save lag (likely tied to PySide6 theming updates) that is still being tuned.
* **Contributions:** Maintained solo for now to keep the project focused and bloat-free. Not currently accepting Pull Requests.

---

## License

Licensed under the **GNU General Public License v3.0 (GPL-3.0)**. You are free to use, study, and modify Ethorax, provided that any distributed modifications remain open source under the same license.

See the [LICENSE](LICENSE) file for the full text.