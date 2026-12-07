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
echo ============================================================================
echo  DANG KHOI DONG COMFYUI ANIME 2D SERVER (PORT %COMFY_PORT%)
echo  - Da bat toi uu 16GB RAM / 4GB VRAM: --fp8_e4m3fn-unet --disable-pinned-memory --cache-none
echo  - Cho 10-20 giay den khi thay dong: To see the GUI go to: http://127.0.0.1:%COMFY_PORT%
echo  - QUAN TRONG: HAY THU NHO (MINIMIZE) CUA SO NAY, KHONG DONG VA KHONG BAM CTRL+C!
echo    Neu cua so nay tat hoac hien "Press any key to continue", app se bao WinError 10061.
echo ============================================================================
cd /d "%COMFY_DIR%"
.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --lowvram --fp8_e4m3fn-unet --disable-pinned-memory --cache-none --listen 127.0.0.1 --port %COMFY_PORT%
set "ERR=%ERRORLEVEL%"
echo.
echo [CANH BAO] ComfyUI da dung (ExitCode=%ERR%). App se KHONG ket noi duoc cho den khi chay lai start_comfyui.bat.
pause
exit /b %ERR%
