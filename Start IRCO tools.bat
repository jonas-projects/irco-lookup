@echo off
rem Starts IRCO lookup on this computer and opens it in the browser.
rem Close this window to stop it.
title IRCO tools
cd /d "%~dp0"
".venv\Scripts\python.exe" localapp\run.py
if errorlevel 1 pause
