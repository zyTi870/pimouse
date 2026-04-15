@echo off
setlocal
cd /d "%~dp0"
python pc\web_viz_server.py
pause
