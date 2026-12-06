@echo off
setlocal
title ComfyUI Anime 2D Server (RTX 3050 Low-VRAM)
set "COMFY_DIR=%~dp0tools\comfyui\runtime\ComfyUI_windows_portable"
if not exist "%COMFY_DIR%\ComfyUI\main.py" (
    echo [LOI] Khong tim thay ComfyUI Portable tai: "%COMFY_DIR%"
    echo Hay kiem tra lai thu muc cai dat hoac xem tools\comfyui\HUONG_DAN_COMFYUI_MIEN_PHI.md
    pause
    exit /b 1
)
set "COMFY_PORT=8188"
if not "%PORT%"=="" set "COMFY_PORT=%PORT%"
cd /d "%COMFY_DIR%"
.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --lowvram --listen 127.0.0.1 --port %COMFY_PORT%
pause

