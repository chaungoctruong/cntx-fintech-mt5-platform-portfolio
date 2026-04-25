@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Deprecated wrapper. Redirecting to legacy\03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat
if not exist "%~dp0legacy\03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat" (
  echo [FAIL] Missing legacy orchestrator wrapper.
  exit /b 1
)
call "%~dp0legacy\03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat" %*
exit /b %errorlevel%
