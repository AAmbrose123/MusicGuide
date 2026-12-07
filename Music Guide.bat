@echo off
rem Starts Music Guide from source (needs Python). First run installs what it needs.
cd /d "%~dp0"
python -c "import webview, mutagen, PIL, certifi, cryptography, imageio_ffmpeg" 2>nul || (
  echo Installing what Music Guide needs...
  python -m pip install --user --upgrade pywebview mutagen pillow certifi cryptography imageio-ffmpeg
)
start "" pythonw music_guide.py
