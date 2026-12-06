@echo off
title ComfyUI Anime 2D Server (RTX 3050 Low-VRAM)
cd /d "%~dp0tools\comfyui\runtime\ComfyUI_windows_portable"
.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --lowvram --listen 127.0.0.1 --port 8188
pause
