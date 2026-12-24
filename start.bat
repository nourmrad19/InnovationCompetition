@echo off
REM ======================================================================
REM  SABIL - one-click start (Windows)
REM  Double-click this file. It will:
REM    1. find Python 3.12+            2. create .venv and install packages
REM    3. prepare .env and data files  4. start the SABIL server (new window)
REM    5. open the dashboard           6. play a demo leak (new window)
REM  Options:  start.bat            -> server + burst demo
REM            start.bat scada      -> server + 40 recorded days (2 real leaks)
REM            start.bat nodemo     -> server only
REM  Stop everything with stop.bat (or close the two windows).
REM ======================================================================
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title SABIL - start
set "PORT=8000"
set "URL=http://localhost:%PORT%"
set "MODE=%~1"
if "%MODE%"=="" set "MODE=demo"

echo.
echo   ===============================================
echo     SABIL  -  Every drop counts
echo     AI and IoT for drinking-water networks
echo   ===============================================
echo.

REM ---------------------------------------------------------------- 1. Python
set "PYEXE="
where py >nul 2>&1 && (
  py -3.12 -c "import sys" >nul 2>&1 && set "PYEXE=py -3.12"
  if not defined PYEXE py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>&1 && set "PYEXE=py -3"
)
if not defined PYEXE (
  where python >nul 2>&1 && python -c "import sys; sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>&1 && set "PYEXE=python"
)
if not defined PYEXE (
  echo [X] Python 3.12 or newer was not found.
  echo     Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo     then double-click start.bat again.
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)
echo [1/6] Python found: %PYEXE%

REM ---------------------------------------------------------------- 2. venv + packages
if not exist ".venv\Scripts\python.exe" (
  echo [2/6] Creating the virtual environment .venv ...
  %PYEXE% -m venv .venv || (echo [X] Could not create .venv & pause & exit /b 1)
)
set "VPY=%CD%\.venv\Scripts\python.exe"
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
  echo [2/6] Installing packages, first time only - a few minutes ...
  "%VPY%" -m pip install --upgrade pip >nul
  "%VPY%" -m pip install -r requirements.txt || (echo [X] Package installation failed, see the messages above. & pause & exit /b 1)
  copy /y requirements.txt ".venv\requirements.installed" >nul
) else (
  echo [2/6] Packages already installed.
)

REM ---------------------------------------------------------------- 3. config + data files
if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo [3/6] Created .env from .env.example - local mode, no cloud account needed.
) else (
  echo [3/6] Using your .env
)
if not exist "data\teams.csv"     copy /y "data\teams.example.csv" "data\teams.csv" >nul
if not exist "data\residents.csv" copy /y "data\residents.example.csv" "data\residents.csv" >nul

REM load .env into this window (empty values are skipped = local defaults)
for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
  set "K=%%A"
  set "V=%%B"
  set "K=!K: =!"
  if defined V (
    for /f "tokens=1 delims=#" %%C in ("!V!") do set "V=%%C"
    for /f "tokens=* delims= " %%D in ("!V!") do set "V=%%D"
    if not "!V!"=="" set "!K!=!V!"
  )
)
REM keep the database outside OneDrive / the project folder (avoids file locks)
if not defined DATABASE_URL (
  if not exist "%LOCALAPPDATA%\SABIL" mkdir "%LOCALAPPDATA%\SABIL"
  set "DBP=%LOCALAPPDATA%\SABIL\sabil.db"
  set "DATABASE_URL=sqlite:///!DBP:\=/!"
)
echo       Database: %DATABASE_URL%

REM ---------------------------------------------------------------- 4. server
call :ping
if not errorlevel 1 (
  echo [4/6] SABIL is already running on %URL%
  goto :up
)
echo [4/6] Starting the SABIL server in a new window ...
start "SABIL server" cmd /k ""%VPY%" -m uvicorn middleware.app:app --host 127.0.0.1 --port %PORT%"
set /a TRIES=0
:waitloop
timeout /t 2 /nobreak >nul
call :ping
if not errorlevel 1 goto :up
set /a TRIES+=1
if %TRIES% lss 60 goto :waitloop
echo [X] The server did not answer after 2 minutes. Look at the "SABIL server" window for the error.
pause
exit /b 1
:up
  set /a TRIES+=1
  if !TRIES! lss 60 goto :waitloop
  echo [X] The server did not answer after 2 minutes. Look at the "SABIL server" window for the error.
  pause
  exit /b 1
)
:up
echo       Server ready.

REM ---------------------------------------------------------------- 5. dashboard
echo [5/6] Opening the dashboard %URL%
start "" "%URL%"

REM ---------------------------------------------------------------- 6. demo
if /i "%MODE%"=="nodemo" (
  echo [6/6] No demo. Play one later with:  start.bat demo
) else if /i "%MODE%"=="scada" (
  echo [6/6] Playing 40 recorded days of L-Town with two real leaks ...
  start "SABIL demo" cmd /k ""%VPY%" -m middleware.replay --scada 2019-01-05 --days 40 --url %URL% --iotda"
) else (
  echo [6/6] Playing a demo burst: watch the dashboard, the siren sounds when SABIL detects it ...
  start "SABIL demo" cmd /k ""%VPY%" -m middleware.replay --cls burst --url %URL% --iotda"
)
echo.
echo   SABIL is running:  %URL%
echo   Technician page links are sent in the (local) SMS log of the server window.
echo   To stop: run stop.bat or close the "SABIL server" window.
echo.
timeout /t 8 >nul
exit /b 0

:ping
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 '%URL%/api/health' | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
exit /b %errorlevel%
