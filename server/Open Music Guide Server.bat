@echo off
rem Opens the server's page on fractal (music folders, phone code). Starts the server if it isn't running.
cd /d "%~dp0"
powershell -NoProfile -Command "try{Invoke-WebRequest -UseBasicParsing http://localhost:48721/api/ping -TimeoutSec 2 | Out-Null; exit 0}catch{exit 1}"
if errorlevel 1 (
  schtasks /run /tn "Music Guide Server" >nul 2>&1
  timeout /t 4 /nobreak >nul
)
start "" http://localhost:48721/
