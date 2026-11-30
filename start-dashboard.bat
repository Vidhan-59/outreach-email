@echo off
REM Opens the outreach dashboard. If the app is already running in the background (it starts at sign-in),
REM this just opens your browser; otherwise it starts the app in this window (close the window to stop it).
cd /d "%~dp0"
python -X utf8 -m outreach
