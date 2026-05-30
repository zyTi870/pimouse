@echo off
setlocal
cd /d "%~dp0"
python -c "import pathlib; p=pathlib.Path('pc/web_viz_server.py').resolve(); s=p.read_text(encoding='utf-8', errors='ignore'); print('WEB_VIZ_FILE=', p); print('WEB_VIZ_HAS_DASHBOARD_BUILD=', ('pimouse-dashboard-v1' in s))"
echo OPEN: http://localhost:8001/
echo OPEN: http://localhost:8001/api/version
echo OPEN: http://localhost:8001/api/status
python -u pc\web_viz_server.py --http-bind 127.0.0.1 --http-port 8001 --udp-bind 0.0.0.0 --udp-port 5005
pause
