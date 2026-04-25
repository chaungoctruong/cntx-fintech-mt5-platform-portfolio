@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Deprecated wrapper. Redirecting to legacy\02_CHI_DUNG_KHI_FIX_GATEWAY.bat
if not exist "%~dp0legacy\02_CHI_DUNG_KHI_FIX_GATEWAY.bat" (
  echo [FAIL] Missing legacy gateway wrapper.
  exit /b 1
)
call "%~dp0legacy\02_CHI_DUNG_KHI_FIX_GATEWAY.bat" %*
exit /b %errorlevel%
