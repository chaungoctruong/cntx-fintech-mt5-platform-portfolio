@echo off
setlocal EnableExtensions
chcp 65001 >nul

net session >nul 2>&1
if not "%errorlevel%"=="0" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

set "NSSM=C:\he_thong_spider\spider\spider\nssm-2.24\win64\nssm.exe"
set "PYTHON=C:\he_thong_spider\venv\Scripts\python.exe"
set "WATCHDOG=C:\he_thong_spider\spider\spider\runner\watchdog.py"
set "ROOT=C:\he_thong_spider\spider\spider\runner"
set "LOGDIR=C:\he_thong_spider\spider\spider\runner\logs"
set "SVC=SpiderGateway"

if not exist "%PYTHON%" exit /b 1
if not exist "%WATCHDOG%" exit /b 1
if not exist "%NSSM%" exit /b 1
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

if /I "%~1"=="stop" goto stop
if /I "%~1"=="restart" goto restart
if /I "%~1"=="remove" goto remove
if /I "%~1"=="start" goto start
call :exists
if "%OK%"=="1" (
  "%NSSM%" status "%SVC%" | findstr /I "SERVICE_RUNNING" >nul 2>&1
  if not errorlevel 1 (
    echo [INFO] %SVC% already running. Nothing to start.
    exit /b 0
  )
)
goto install

:is_running
"%NSSM%" status "%SVC%" | findstr /I "SERVICE_RUNNING" >nul 2>&1
if not errorlevel 1 (
  exit /b 0
)
exit /b 1

:exists
set "OK=0"
"%NSSM%" status "%SVC%" >nul 2>&1
if "%errorlevel%"=="0" set "OK=1"
exit /b 0

:install
call :exists
if "%OK%"=="0" (
  "%NSSM%" install "%SVC%" "%PYTHON%" "%WATCHDOG%" --mode gateway
) else (
  echo Updating gateway service configuration...
)
"%NSSM%" set "%SVC%" Application "%PYTHON%"
"%NSSM%" set "%SVC%" AppParameters "C:\he_thong_spider\spider\spider\runner\watchdog.py --mode gateway"
"%NSSM%" set "%SVC%" AppDirectory "%ROOT%"
"%NSSM%" set "%SVC%" AppStdout "%LOGDIR%\gateway_service_out.log"
"%NSSM%" set "%SVC%" AppStderr "%LOGDIR%\gateway_service_err.log"
"%NSSM%" set "%SVC%" AppRotateFiles 1
"%NSSM%" set "%SVC%" AppRotateOnline 1
"%NSSM%" set "%SVC%" AppRotateBytes 10485760
"%NSSM%" set "%SVC%" AppStopMethodConsole 15000
"%NSSM%" set "%SVC%" AppStopMethodWindow 15000
"%NSSM%" set "%SVC%" AppStopMethodThreads 15000
"%NSSM%" set "%SVC%" Start SERVICE_AUTO_START
call :is_running
if not errorlevel 1 (
  echo [INFO] %SVC% already running. Nothing to start.
  exit /b 0
)
"%NSSM%" start "%SVC%"
if "%errorlevel%"=="0" exit /b 0
call :is_running
if not errorlevel 1 (
  echo [INFO] %SVC% already running. Nothing to start.
  exit /b 0
)
exit /b %errorlevel%

:start
"%NSSM%" start "%SVC%"
exit /b %errorlevel%

:stop
"%NSSM%" stop "%SVC%"
exit /b %errorlevel%

:restart
"%NSSM%" restart "%SVC%"
exit /b %errorlevel%

:remove
"%NSSM%" stop "%SVC%" >nul 2>&1
"%NSSM%" remove "%SVC%" confirm
exit /b %errorlevel%
