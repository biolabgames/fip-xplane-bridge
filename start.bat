@echo off
REM Change this to your Steam Machine's IP address
set XPLANE_IP=192.168.1.60

cd /d "%~dp0"
py fip_xplane.py --xplane %XPLANE_IP%
pause
