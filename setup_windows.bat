@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

set "VENV_DIR=.venv"
set "VENV_PY=.venv\Scripts\python.exe"
set "CORE_REQ=core\requirements.txt"
set "HASH_FILE=.venv\.req_hash"
set "SHORTCUT_NAME=Ethorax.lnk"
set "FORCE_SYNC=0"
if /I "%~1"=="--force" set "FORCE_SYNC=1"
if /I "%~1"=="-f" set "FORCE_SYNC=1"

echo.
echo ==================================================
echo   Ethorax Setup (Windows)
echo ==================================================
echo.

echo [1/4] Checking Python 3 installation...
set "SYS_PY="
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys" >nul 2>&1
    if not errorlevel 1 set "SYS_PY=py -3"
)
if not defined SYS_PY (
    where python >nul 2>&1
    if not errorlevel 1 (
        python -c "import sys" >nul 2>&1
        if not errorlevel 1 set "SYS_PY=python"
    )
)

if not defined SYS_PY (
    echo [ERROR] Python 3 was not found on PATH.
    echo         Please install Python 3.10+ and check "Add python.exe to PATH", then re-run this setup.
    echo.
    set /p "_=Press Enter to exit this window..."
    exit /b 1
)

echo [2/4] Preparing local virtual environment (.venv)...
set "NEED_VENV=0"
if not exist "%VENV_PY%" set "NEED_VENV=1"
if "%NEED_VENV%"=="0" (
    "%VENV_PY%" -c "import sys, pip" >nul 2>&1
    if errorlevel 1 set "NEED_VENV=1"
)

if "%NEED_VENV%"=="1" (
    echo       Creating .venv...
    if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
    %SYS_PY% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        echo.
        set /p "_=Press Enter to exit this window..."
        exit /b 1
    )
    if exist "%HASH_FILE%" del /f /q "%HASH_FILE%"
) else (
    echo       Existing .venv is healthy.
)

echo [3/4] Checking core and extension dependencies...
"%VENV_PY%" -c "import hashlib, pathlib; h=hashlib.sha256(); files=[p for p in [pathlib.Path('core/requirements.txt')]+sorted(pathlib.Path('extensions').glob('*/requirements.txt')) if p.is_file()]; [h.update((p.as_posix()+'\n').encode('utf-8')+p.read_bytes()+b'\n') for p in files]; pathlib.Path('.venv/.req_hash.tmp').write_text(h.hexdigest(), encoding='utf-8')"
if errorlevel 1 (
    echo [ERROR] Failed to compute requirements hash.
    echo.
    set /p "_=Press Enter to exit this window..."
    exit /b 1
)

set "CURRENT_HASH="
if exist ".venv\.req_hash.tmp" (
    set /p CURRENT_HASH=<".venv\.req_hash.tmp"
    del /f /q ".venv\.req_hash.tmp"
)

set "SAVED_HASH="
if exist "%HASH_FILE%" (
    set /p SAVED_HASH=<"%HASH_FILE%"
)

set "ALL_OK=1"
set "SKIP_PIP=0"
if "%FORCE_SYNC%"=="0" (
    if "%CURRENT_HASH%"=="%SAVED_HASH%" (
        set "SKIP_PIP=1"
        echo       Dependencies are already up to date. Tip: run with --force to reinstall.
    )
)

if "%SKIP_PIP%"=="0" (
    echo       Updating pip...
    "%VENV_PY%" -m pip install --upgrade pip
    if errorlevel 1 (
        echo [WARN] pip upgrade returned exit code !ERRORLEVEL!. Continuing with existing pip...
    )

    if exist "%CORE_REQ%" (
        echo       Installing core dependencies: %CORE_REQ%
        "%VENV_PY%" -m pip install -r "%CORE_REQ%"
        if errorlevel 1 (
            echo [ERROR] Core dependency installation failed for %CORE_REQ% with exit code !ERRORLEVEL!.
            echo         Check the pip output above for the exact package error.
            echo.
            set /p "_=Press Enter to exit this window..."
            exit /b 1
        )
    ) else (
        echo [WARN] %CORE_REQ% not found.
    )

    if exist "extensions" (
        for /d %%D in (extensions\*) do (
            if exist "%%D\extension.json" (
                if exist "%%D\requirements.txt" (
                    echo       Installing extension dependencies: %%D\requirements.txt
                    "%VENV_PY%" -m pip install -r "%%D\requirements.txt"
                    if errorlevel 1 (
                        echo [WARN] Failed installing %%D\requirements.txt with exit code !ERRORLEVEL!.
                        echo        Check the pip output above for details.
                        set "ALL_OK=0"
                    ) else (
                        echo       Successfully installed %%D\requirements.txt
                    )
                ) else (
                    echo [WARN] %%D has extension.json but no requirements.txt - skipping pip install.
                )
            )
        )
    )

    if "!ALL_OK!"=="1" (
        >"%HASH_FILE%" echo %CURRENT_HASH%
    )
)

echo [4/4] Generating %SHORTCUT_NAME% shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$root = (Get-Location).Path; " ^
    "$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'; " ^
    "if (-not (Test-Path $pyw)) { $pyw = Join-Path $root '.venv\Scripts\python.exe' }; " ^
    "$ws = New-Object -ComObject WScript.Shell; " ^
    "$sc = $ws.CreateShortcut((Join-Path $root 'Ethorax.lnk')); " ^
    "$sc.TargetPath = $pyw; " ^
    "$sc.Arguments = 'core\app.py'; " ^
    "$sc.WorkingDirectory = $root; " ^
    "$sc.Description = 'Ethorax AI Command Overlay'; " ^
    "$sc.Save();"

if errorlevel 1 (
    echo [WARN] Could not generate %SHORTCUT_NAME% automatically. PowerShell exit code: !ERRORLEVEL!.
    set "ALL_OK=0"
) else (
    echo       Created %SHORTCUT_NAME% in the Ethorax folder.
)

echo.
echo ==================================================
if "%ALL_OK%"=="1" (
    echo   Setup successfully completed!
    echo   You can now run Ethorax using the Ethorax.lnk shortcut.
) else (
    echo   Setup finished with warnings.
    echo   Please review the messages above and re-run setup_windows.bat if needed.
)
echo ==================================================
echo.
set /p "_=Press Enter to exit this window..."
exit /b 0
