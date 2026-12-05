@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0apply_hotfix.ps1" -InstalledDirectory "%~1"
set "hotfix_result=%ERRORLEVEL%"
echo.
pause
exit /b %hotfix_result%
