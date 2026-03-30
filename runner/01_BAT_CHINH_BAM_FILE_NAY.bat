@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [INFO] Starting gateway service via NSSM...
call "%~dp0\02_CHI_DUNG_KHI_FIX_GATEWAY.bat"
if errorlevel 1 (
  echo [FAIL] Gateway service failed to start.
  exit /b 1
)

echo [INFO] Installing or updating orchestrator user-session task...
call "%~dp0\03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat"
if errorlevel 1 (
  echo [FAIL] Orchestrator task failed to install or start.
  exit /b 1
)

echo [DONE] Gateway is protected by NSSM. Orchestrator is protected by Scheduled Task plus watchdog.
exit /b 0
