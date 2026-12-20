@echo off
REM Steam Machine IP and the "Port we receive on" from X-Plane Settings > Network
set XPLANE_IP=192.168.1.60
set XPLANE_PORT=49010

cd /d "%~dp0"
py fip_xplane.py --xplane %XPLANE_IP% --port %XPLANE_PORT%
pause
