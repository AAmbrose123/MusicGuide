@echo off
rem Starts Music Guide from source (needs Python). First run installs what it needs.
cd /d "%~dp0"
python -c "import webview, mutagen, PIL, certifi" 2>nul || (
  echo First run: installing pywebview, mutagen, pillow and certifi...
  python -m pip install --user --upgrade pywebview mutagen pillow certifi
)
start "" pythonw music_guide.py
