@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0apply_program_update.ps1" %*
if errorlevel 1 pause
