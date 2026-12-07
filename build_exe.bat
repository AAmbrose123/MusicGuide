@echo off
rem Builds a single MusicGuide.exe in the dist folder (no Python needed to run it).
cd /d "%~dp0"
python -m pip install --user --upgrade pyinstaller pywebview mutagen pillow certifi cryptography imageio-ffmpeg
python -m PyInstaller --noconfirm --onefile --windowed --name MusicGuide --icon MusicGuide.ico --add-data "music_ui.html;." --add-data "phone_ui.html;." --add-data "MusicGuide.ico;." --add-data "phone;phone" --collect-all webview --collect-submodules mutagen --hidden-import cryptography --collect-all imageio_ffmpeg music_guide.py
echo.
echo Built: %~dp0dist\MusicGuide.exe
pause
