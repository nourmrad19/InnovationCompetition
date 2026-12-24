@echo off
REM SABIL - stop the server and the demo started by start.bat
taskkill /fi "WINDOWTITLE eq SABIL server*" /t /f >nul 2>&1
taskkill /fi "WINDOWTITLE eq SABIL demo*" /t /f >nul 2>&1
echo SABIL stopped.
timeout /t 3 >nul
