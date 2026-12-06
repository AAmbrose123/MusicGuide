@echo off
rem ================================================================
rem  Music Guide Server - run this ONCE on fractal (the PC with the music).
rem  It installs what it needs, opens the firewall port for the phone app,
rem  makes the server start by itself whenever you sign in to fractal, and starts it now.
rem  Doesn't need winget: Python and ffmpeg are downloaded straight from their own websites.
rem ================================================================
net session >nul 2>&1
if errorlevel 1 (
  echo Asking for administrator permission ^(needed for the firewall^)...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
title Music Guide Server setup
set "PS=powershell -NoProfile -ExecutionPolicy Bypass -Command [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;$ProgressPreference='SilentlyContinue';"

call :findpython
if not defined PY (
  echo Downloading Python 3.12 from python.org ^(about 27 MB^)...
  %PS% "Invoke-WebRequest -UseBasicParsing 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile \"$env:TEMP\python-setup.exe\""
  if not exist "%TEMP%\python-setup.exe" goto nopython
  echo Installing Python ^(takes a minute or two^)...
  "%TEMP%\python-setup.exe" /quiet InstallAllUsers=1 PrependPath=1 Include_test=0 Include_launcher=1
  del "%TEMP%\python-setup.exe" >nul 2>&1
  call :findpython
)
if not defined PY goto nopython
echo Using Python: %PY%

echo Installing the add-ons Music Guide uses...
"%PY%" -m pip install --upgrade --quiet --disable-pip-version-check mutagen pillow certifi
if errorlevel 1 (
  echo.
  echo Couldn't install the add-ons. Check fractal's internet connection and run this again.
  pause
  exit /b 1
)

where ffmpeg >nul 2>&1
if errorlevel 1 if not exist "%~dp0ffmpeg.exe" (
  echo Downloading ffmpeg ^(about 140 MB, for WMA/APE files and the phone's data saver^)...
  %PS% "Invoke-WebRequest -UseBasicParsing 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' -OutFile \"$env:TEMP\ffmpeg.zip\"; Add-Type -A System.IO.Compression.FileSystem; $z=[IO.Compression.ZipFile]::OpenRead(\"$env:TEMP\ffmpeg.zip\"); $e=$z.Entries | Where-Object { $_.FullName -like '*/bin/ffmpeg.exe' } | Select-Object -First 1; [IO.Compression.ZipFileExtensions]::ExtractToFile($e, '%~dp0ffmpeg.exe', $true); $z.Dispose(); Remove-Item \"$env:TEMP\ffmpeg.zip\""
  if not exist "%~dp0ffmpeg.exe" echo   ^(ffmpeg didn't download - music still plays, but WMA/APE songs and the data saver won't work^)
)

echo Opening port 48721 for the phone app...
netsh advfirewall firewall delete rule name="Music Guide Server" >nul 2>&1
netsh advfirewall firewall add rule name="Music Guide Server" dir=in action=allow protocol=TCP localport=48721 profile=any >nul

for %%i in ("%PY%") do set "PYW=%%~dpipythonw.exe"
if not exist "%PYW%" set "PYW=%PY%"
echo Making it start by itself when you sign in to this PC...
schtasks /create /f /tn "Music Guide Server" /sc onlogon /rl limited /tr "\"%PYW%\" \"%~dp0music_guide.py\" --server" >nul

echo Starting the server...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*music_guide.py*--server*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
start "" "%PYW%" "%~dp0music_guide.py" --server
timeout /t 5 /nobreak >nul
start "" http://localhost:48721/
echo.
echo Done! The setup page is open in your browser:
echo  1. Add your music folder there (type its path, e.g. D:\Music).
echo  2. Click the gear button to see the phone code and how to install the app.
echo.
pause
exit /b 0

:nopython
echo.
echo Couldn't download or install Python automatically.
echo Install it by hand from https://www.python.org/downloads/  (tick "Add python.exe to PATH"),
echo then run this file again.
start "" https://www.python.org/downloads/
pause
exit /b 1

:findpython
rem A real Python: on PATH (not the Microsoft Store shortcut), or in the usual install folders.
set "PY="
for %%c in (python.exe) do if not "%%~$PATH:c"=="" set "PY=%%~$PATH:c"
if defined PY echo %PY% | find /i "WindowsApps" >nul && set "PY="
if defined PY exit /b 0
for /d %%d in ("%ProgramFiles%\Python3*" "%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~d\python.exe" set "PY=%%~d\python.exe"
if defined PY exit /b 0
for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%p"
exit /b 0
