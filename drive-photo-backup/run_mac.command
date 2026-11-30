#!/bin/bash
# Double-click this file on a Mac to start Drive Photo Backup.
# The first run sets things up (takes a minute); later runs start straight away.
cd "$(dirname "$0")" || exit 1

pause() { read -r -p "Press Enter to close this window..."; }

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed."
  echo "Download it from https://www.python.org/downloads/macos/ , install it, then double-click this file again."
  pause; exit 1
fi
if ! python3 -c "import tkinter" >/dev/null 2>&1; then
  echo "Your Python can't show app windows (tkinter is missing)."
  echo "Install Python from https://www.python.org/downloads/macos/ , then double-click this file again."
  pause; exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting things up..."
  python3 -m venv .venv || { echo "Could not set up Python environment."; pause; exit 1; }
fi
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt \
  || { echo "Could not install the required Google libraries (check your internet connection)."; pause; exit 1; }

echo "Starting Drive Photo Backup... (keep this window open while the app runs)"
.venv/bin/python photo_backup_app.py
