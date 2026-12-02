@echo off
cd /d "%~dp0backend"
start "" "%~dp0backend\.venv\Scripts\pythonw.exe" launcher.py
