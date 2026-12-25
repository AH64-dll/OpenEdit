@echo off
setlocal
set "ORCA_PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
"%ORCA_PS%" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install-Orca.ps1" -Graphics
set "ORCA_RC=%ERRORLEVEL%"
if not "%ORCA_RC%"=="0" pause
exit /b %ORCA_RC%
