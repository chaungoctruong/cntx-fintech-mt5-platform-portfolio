@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Legacy split-stack wrapper. Prefer START_CLUSTER_WATCHDOG.bat.

net session >nul 2>&1
if not "%errorlevel%"=="0" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

set "TASK=%SPIDER_ORCHESTRATOR_TASK%"
if not defined TASK set "TASK=SpiderOrchestrator"
set "SETUP_PS1=%~dp0support_install_orchestrator_task.ps1"

if /I "%~1"=="stop" goto stop
if /I "%~1"=="status" goto status
if /I "%~1"=="restart" goto restart
if /I "%~1"=="remove" goto remove
if /I "%~1"=="start" goto start

if not exist "%SETUP_PS1%" exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%SETUP_PS1%"
if errorlevel 1 exit /b 1
schtasks /Query /TN "%TASK%" /V /FO LIST | findstr /I /C:"Status:                               Running" >nul 2>&1
if not errorlevel 1 (
  echo [INFO] %TASK% already running. Nothing to start.
  exit /b 0
)
schtasks /Run /TN "%TASK%" >nul 2>&1
schtasks /Query /TN "%TASK%" /V /FO LIST
exit /b %errorlevel%

:start
schtasks /Run /TN "%TASK%"
exit /b %errorlevel%

:stop
schtasks /End /TN "%TASK%"
exit /b %errorlevel%

:restart
schtasks /End /TN "%TASK%" >nul 2>&1
timeout /t 2 /nobreak >nul
schtasks /Run /TN "%TASK%"
exit /b %errorlevel%

:status
schtasks /Query /TN "%TASK%" /V /FO LIST
exit /b %errorlevel%

:remove
schtasks /End /TN "%TASK%" >nul 2>&1
schtasks /Delete /TN "%TASK%" /F
exit /b %errorlevel%
