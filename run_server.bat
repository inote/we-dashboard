@echo off
rem aegis_server (server PC) - see docs\server-dashboard.md
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
".venv\Scripts\python.exe" -m aegis_server -c config\server.yaml --open
pause
