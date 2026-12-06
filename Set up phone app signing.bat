@echo off
rem One time only: lets GitHub sign the phone app with YOUR key, so updates install over the app you already have.
rem The key file (android\music-guide.jks) never goes into the repository - GitHub keeps it as a private secret.
cd /d "%~dp0"
if not exist "android\music-guide.jks" (echo android\music-guide.jks is missing & pause & exit /b 1)
powershell -NoProfile -Command "[Convert]::ToBase64String([IO.File]::ReadAllBytes('android\music-guide.jks')) | Set-Clipboard"
start "" "https://github.com/AAmbrose123/MusicGuide/settings/secrets/actions/new"
echo.
echo A GitHub page is opening. The signing key is already copied.
echo.
echo   1. Name:   MG_KEYSTORE_B64
echo      Secret: press Ctrl+V    then click "Add secret"
echo.
echo   2. Click "New repository secret" again
echo      Name:   MG_KS_PASS
echo      Secret: musicguide      then click "Add secret"
echo.
pause
