@echo off
rem Run this ON FRACTAL to undo the old Music Guide Server setup (the phone now connects to your PC's Music Guide instead).
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo Stopping the server...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*music_guide.py*--server*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
echo Removing it from startup...
schtasks /delete /f /tn "Music Guide Server" >nul 2>&1
echo Closing the firewall port...
netsh advfirewall firewall delete rule name="Music Guide Server" >nul 2>&1
echo.
echo Done. You can now delete the Music Guide Server folder on fractal.
echo (Python and ffmpeg stay installed - they don't run by themselves.)
pause
