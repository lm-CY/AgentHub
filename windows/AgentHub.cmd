@echo off
setlocal
pushd "%~dp0"
set "PY=%~dp0runtime\python\python.exe"
if /i "%~1"=="demo" (
  "%PY%" -B -X utf8 -m agenthub.console --demo
  goto done
)
if /i "%~1"=="check" (
  "%PY%" -B -X utf8 -m agenthub.installer --verify
  goto done
)
set "DATA=%LOCALAPPDATA%\AgentHub"
if defined AGENTHUB_DIR set "DATA=%AGENTHUB_DIR%"
if not exist "%DATA%\components.json" (
  echo First start: run Install.cmd to install, or AgentHub.cmd demo to preview.
  pause
  exit /b 1
)
set "ACTION=open"
for %%V in (open status stop start retry pause resume) do if /i "%~1"=="%%V" set "ACTION=%%V"
"%PY%" -B -X utf8 -m agenthub.supervisor %ACTION% --data "%DATA%"
:done
if errorlevel 1 (
  pause
  popd
  exit /b 1
)
popd
exit /b 0
