@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Manual utility moved to runner\tools. Redirecting.
if not exist "%~dp0tools\04_CAP_NHAT_CODE_KHONG_RESTART.bat" (
  echo [FAIL] Missing tools wrapper.
  exit /b 1
)
call "%~dp0tools\04_CAP_NHAT_CODE_KHONG_RESTART.bat" %*
exit /b %errorlevel%
