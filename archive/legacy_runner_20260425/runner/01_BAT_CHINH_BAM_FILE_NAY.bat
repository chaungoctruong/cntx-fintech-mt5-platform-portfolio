@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Deprecated entrypoint. Redirecting to cluster watchdog installer.
if not exist "%~dp0\START_CLUSTER_WATCHDOG.bat" (
  echo [FAIL] Missing START_CLUSTER_WATCHDOG.bat
  exit /b 1
)
call "%~dp0\START_CLUSTER_WATCHDOG.bat" %*
exit /b %errorlevel%
