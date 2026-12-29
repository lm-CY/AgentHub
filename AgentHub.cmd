@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0"
if not defined AGENTHUB_DIR set "AGENTHUB_DIR=%LOCALAPPDATA%\AgentHub"
if not exist "%AGENTHUB_DIR%\components.json" if exist "%LOCALAPPDATA%\AgentHub-Pilot\components.json" set "AGENTHUB_DIR=%LOCALAPPDATA%\AgentHub-Pilot"
set "BUNDLE=%AGENTHUB_DIR%\releases\0.2.0"
if exist "%BUNDLE%\runtime\python\python.exe" (
  if /i "%~1"=="--demo" (
    call "%BUNDLE%\AgentHub.cmd" demo
  ) else (
    call "%BUNDLE%\AgentHub.cmd" "%~1"
  )
  popd
  exit /b
)
if not defined AGENTHUB_PYTHON set "AGENTHUB_PYTHON=python.exe"
echo Source preview only. For Windows installation use the standalone ZIP.
"%AGENTHUB_PYTHON%" -B -X utf8 -m agenthub.console --demo
if errorlevel 1 pause
popd
