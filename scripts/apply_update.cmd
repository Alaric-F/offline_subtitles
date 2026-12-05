@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0apply_update.ps1" %*
set "update_result=%ERRORLEVEL%"
echo.
if not "%update_result%"=="0" echo Update did not finish. Read the message above.
pause
exit /b %update_result%
