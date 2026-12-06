@echo off
rem Puts Music Guide on GitHub / publishes a new version - the real work is in release.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0release.ps1"
if errorlevel 1 pause
