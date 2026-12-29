@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "HUB_PY=%AGENTHUB_PYTHON%"
set "HUB_OPT="
if defined HUB_PY goto start
for /f "delims=" %%P in ('powershell.exe -NoProfile -NonInteractive -Command "$r=Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' | Sort-Object Version -Descending | Select-Object -First 1; if($r){$p=Join-Path $r.InstallLocation 'dependencies\python\python.exe';if(Test-Path -LiteralPath $p){$p}}" 2^>nul') do set "HUB_PY=%%P"
if defined HUB_PY goto start
where.exe py.exe >nul 2>&1
if not errorlevel 1 (
  set "HUB_PY=py.exe"
  set "HUB_OPT=-3"
  goto start
)
set "HUB_PY=python.exe"
:start
"%HUB_PY%" %HUB_OPT% -B -c "import sys,sqlite3; assert sys.version_info >= (3,10); from agenthub.console import AddressBook" || goto missing
if /i "%~1"=="--check" goto done
if /i "%~1"=="--demo" goto demo
if not defined AGENTHUB_DIR set "AGENTHUB_DIR=%LOCALAPPDATA%\AgentHub-Pilot"
if not exist "%AGENTHUB_DIR%\hub\admin.json" goto demo
"%HUB_PY%" %HUB_OPT% -B -m agenthub.console --root "%AGENTHUB_DIR%\hub" --gateway-file "%AGENTHUB_DIR%\dsh.gateway.json" --gateway-file "%AGENTHUB_DIR%\codex.gateway.json"
if errorlevel 1 goto failed
goto done
:demo
echo Local demo only. Close this window or press Ctrl+C to stop.
"%HUB_PY%" %HUB_OPT% -B -m agenthub.console --demo
if errorlevel 1 goto failed
:done
popd
exit /b 0
:missing
echo Python 3.10+ with SQLite required. Set AGENTHUB_PYTHON to your python.exe path.
:failed
popd
if /i not "%~1"=="--check" pause
exit /b 1
