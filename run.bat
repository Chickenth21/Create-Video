@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Dang tao moi truong Python ao (.venv)...
    python -m venv ".venv"
    if errorlevel 1 (
        echo Khong tim thay Python. Vui long cai Python 3.11+ va thu lai.
        pause
        exit /b 1
    )
    echo [2/2] Dang cai dat thu vien PySide6, google-genai, Pillow, edge-tts...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Loi khi cai dat thu vien.
        pause
        exit /b 1
    )
) else (
    ".venv\Scripts\python.exe" -c "import PySide6, google.genai, PIL, edge_tts, requests, aiohttp" >nul 2>&1
    if errorlevel 1 (
        echo [Cap nhat] Dang bo sung thu vien con thieu tu requirements.txt...
        ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    )
)

".venv\Scripts\python.exe" main.py
if errorlevel 1 (
    echo Ung dung thoat voi ma loi %errorlevel%.
    pause
)

