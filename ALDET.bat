@echo off
setlocal EnableDelayedExpansion
REM ALDET from source on Windows (end users: download ALDET.exe from the Releases page).
REM The first run creates a private Python environment (.venv_win) with _internal\requirements.txt.
chcp 65001 >nul
pushd "%~dp0"

if not exist ".venv_win\.aldet_ready" (
    echo ALDET - first-time setup: creating .venv_win and installing components...
    REM "py -3" first: on Windows 10/11 "python" may be the Microsoft Store shortcut, which
    REM opens the Store instead of running Python. Each candidate must really be Python 3.10+.
    set "PY="
    py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=py -3"
    if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=python"
    if not defined PY (
        echo [Error] Python 3.10+ not found. Install it from https://www.python.org/downloads/
        echo         and check "Add Python to PATH" during installation.
        goto :fail
    )
    if exist ".venv_win" rmdir /s /q ".venv_win"
    !PY! -m venv .venv_win || goto :fail
    ".venv_win\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
    ".venv_win\Scripts\python.exe" -m pip install -r _internal\requirements.txt || goto :fail
    type nul > ".venv_win\.aldet_ready"
)

start "" ".venv_win\Scripts\pythonw.exe" _internal\src\gui_app.py
popd
exit /b 0

:fail
echo [Error] Setup did not finish. Delete the .venv_win folder and run ALDET.bat again.
popd
pause
exit /b 1
