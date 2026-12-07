@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
title ALDET - Academic Literature Data Extractor

pushd "%~dp0\..\.."
if not exist "_internal\src\gui_app.py" (
    echo [Error] Could not locate _internal\src\gui_app.py from "%CD%".
    popd
    pause
    exit /b 1
)

REM 1. Load environment variables from .env if present
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        set "KEY=%%A"
        set "VAL=%%B"
        if not "!KEY!"=="" (
            set "VAL=!VAL:"=!"
            set "VAL=!VAL:'=!"
            set "!KEY!=!VAL!"
        )
    )
)

REM 2. Locate or create Windows virtual environment (relative to current ALDET folder)
set "VENV_DIR="
if exist ".venv\Scripts\python.exe" (
    set "VENV_DIR=.venv"
) else if exist ".venv_win\Scripts\python.exe" (
    set "VENV_DIR=.venv_win"
) else (
    echo.
    echo   ALDET - First-Time Setup
    echo   Creating local Python environment (.venv_win) and installing GUI ^& AI libraries...
    echo.
    where python >nul 2>&1
    if !errorlevel!==0 (
        python -m venv .venv_win
    ) else (
        where py >nul 2>&1
        if !errorlevel!==0 (
            py -3 -m venv .venv_win
        ) else (
            echo   [Error] Python 3 not found.
            echo   Please install Python 3.10+ from https://www.python.org/downloads/
            echo   Important: Check "Add Python to PATH" during installation.
            popd
            pause
            exit /b 1
        )
    )
    if not exist ".venv_win\Scripts\python.exe" (
        echo   [Error] Could not create Python virtual environment (.venv_win).
        popd
        pause
        exit /b 1
    )
    ".venv_win\Scripts\python.exe" -m pip install --upgrade pip
    ".venv_win\Scripts\python.exe" -m pip install -r _internal\requirements.txt
    if !errorlevel! neq 0 (
        echo   [Error] Failed to install required Python packages from _internal\requirements.txt.
        popd
        pause
        exit /b 1
    )
    set "VENV_DIR=.venv_win"
)

REM 3. Verify PySide6-Essentials GUI runtime (no terminal fallback)
"%VENV_DIR%\Scripts\python.exe" -c "import PySide6.QtWidgets" >nul 2>&1
if !errorlevel! neq 0 (
    echo Installing ALDET Graphical Interface (PySide6-Essentials)...
    "%VENV_DIR%\Scripts\python.exe" -m pip install PySide6-Essentials
    "%VENV_DIR%\Scripts\python.exe" -c "import PySide6.QtWidgets" >nul 2>&1
    if !errorlevel! neq 0 (
        echo.
        echo   [Error] ALDET Graphical Interface (PySide6-Essentials) failed to start.
        echo   Run: "%VENV_DIR%\Scripts\python.exe" -m pip install -r _internal\requirements.txt
        popd
        pause
        exit /b 1
    )
)

REM 4. Best-effort: Create ALDET.lnk shortcut with icon using env var (safe with spaces/quotes)
if not exist "ALDET.lnk" if exist "_internal\assets\aldet_icon.ico" (
    set "ALDET_ROOT=%CD%"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$r=$env:ALDET_ROOT; $ws=New-Object -ComObject WScript.Shell; $s=$ws.CreateShortcut((Join-Path $r 'ALDET.lnk')); $s.TargetPath=(Join-Path $r '_internal\bin\START_ALDET.bat'); $s.WorkingDirectory=$r; $s.IconLocation=(Join-Path $r '_internal\assets\aldet_icon.ico'); $s.WindowStyle=7; $s.Save()" >nul 2>&1
)

REM 5. Launch native windowless GUI via pythonw.exe (log startup stderr if any)
if not exist "_internal\logs" mkdir "_internal\logs"
if exist "%VENV_DIR%\Scripts\pythonw.exe" (
    start "" "%VENV_DIR%\Scripts\pythonw.exe" _internal\src\gui_app.py
) else (
    start "" "%VENV_DIR%\Scripts\python.exe" _internal\src\gui_app.py
)
popd
exit /b 0
