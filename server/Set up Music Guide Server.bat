@echo off
rem ================================================================
rem  Music Guide Server - run this ONCE on fractal (the PC with the music).
rem  It installs what it needs, opens the firewall port for the phone app,
rem  makes the server start by itself whenever you sign in to fractal, and starts it now.
rem ================================================================
net session >nul 2>&1
if errorlevel 1 (
  echo Asking for administrator permission ^(needed for the firewall^)...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
title Music Guide Server setup

set "PY="
for %%c in (python.exe) do if not "%%~$PATH:c"=="" set "PY=%%~$PATH:c"
if defined PY echo %PY% | find /i "WindowsApps" >nul && set "PY="
if not defined PY if exist "C:\Program Files\Python312\python.exe" set "PY=C:\Program Files\Python312\python.exe"
if not defined PY (
  echo Installing Python 3.12 ...
  winget install -e --id Python.Python.3.12 --scope machine --accept-source-agreements --accept-package-agreements
  set "PY=C:\Program Files\Python312\python.exe"
)
if not exist "%PY%" (
  echo.
  echo Couldn't find or install Python. Install it from https://www.python.org/downloads/ then run this again.
  pause
  exit /b 1
)
echo Using %PY%
"%PY%" -m pip install --upgrade --quiet mutagen pillow certifi

where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo Installing ffmpeg ^(for WMA/APE files and the phone's data saver^)...
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)

echo Opening port 48721 for the phone app...
netsh advfirewall firewall delete rule name="Music Guide Server" >nul 2>&1
netsh advfirewall firewall add rule name="Music Guide Server" dir=in action=allow protocol=TCP localport=48721 profile=any >nul

for %%i in ("%PY%") do set "PYW=%%~dpipythonw.exe"
echo Making it start by itself when you sign in to this PC...
schtasks /create /f /tn "Music Guide Server" /sc onlogon /rl limited /tr "\"%PYW%\" \"%~dp0music_guide.py\" --server" >nul

echo Starting the server...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*music_guide.py*--server*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
start "" "%PYW%" "%~dp0music_guide.py" --server
timeout /t 4 /nobreak >nul
start "" http://localhost:48721/
echo.
echo Done! The setup page is open in your browser:
echo  1. Add your music folder there.
echo  2. Click the gear button to see the phone code and how to install the app.
echo.
pause
