@echo off
setlocal EnableExtensions
chcp 65001 >nul

for %%I in ("%~dp0..") do set "REPO_ROOT=%%~fI"

set "GIT=%SPIDER_GIT%"
if not defined GIT set "GIT=C:\Program Files\Git\cmd\git.exe"
if not exist "%GIT%" set "GIT=git"

if not exist "%GIT%" (
  echo git.exe not found.
  exit /b 1
)

echo [INFO] Updating code only. Service will keep running unchanged.
"%GIT%" -C "%REPO_ROOT%" pull --ff-only
if errorlevel 1 (
  echo [FAIL] Update failed. Nothing was restarted.
  exit /b 1
)

echo [DONE] Code updated on disk.
