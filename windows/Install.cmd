@echo off
setlocal
pushd "%~dp0"
echo AgentHub for Windows x64 - current user only
echo This installs the local hub and DSH gateway and enables login startup.
echo No Codex installation or account is required. Client plugins are opt-in.
"runtime\python\python.exe" -B -X utf8 -m agenthub.installer
if errorlevel 1 goto failed
echo Done. To reopen the dashboard double-click the AgentHub tray icon.
popd
exit /b 0
:failed
echo Installation not completed. Read WINDOWS.md for manual setup.
pause
popd
exit /b 1
