@echo off
setlocal EnableExtensions
chcp 65001 >nul

echo [WARN] Legacy split-stack wrapper. Prefer START_CLUSTER_WATCHDOG.bat.

net session >nul 2>&1
if not "%errorlevel%"=="0" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

for %%I in ("%~dp0.") do set "ROOT=%%~fI"
for %%I in ("%ROOT%\..") do set "REPO_ROOT=%%~fI"

set "NSSM=%SPIDER_NSSM%"
if not defined NSSM set "NSSM=%REPO_ROOT%\nssm-2.24\win64\nssm.exe"
if not exist "%NSSM%" (
  for /f "delims=" %%I in ('where nssm.exe 2^>nul') do if not defined NSSM_FOUND set "NSSM=%%~fI" & set "NSSM_FOUND=1"
)

set "PYTHON=%SPIDER_PYTHON%"
if not defined PYTHON set "PYTHON=%REPO_ROOT%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=%REPO_ROOT%\venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  for /f "delims=" %%I in ('where python 2^>nul') do if not defined PYTHON_FOUND set "PYTHON=%%~fI" & set "PYTHON_FOUND=1"
)

set "WATCHDOG=%SPIDER_WATCHDOG%"
if not defined WATCHDOG set "WATCHDOG=%ROOT%\watchdog.py"

set "LOGDIR=%SPIDER_LOGDIR%"
if not defined LOGDIR set "LOGDIR=%ROOT%\logs"

set "SVC=%SPIDER_GATEWAY_SERVICE%"
if not defined SVC set "SVC=SpiderGateway"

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
"%NSSM%" set "%SVC%" AppParameters "\"%WATCHDOG%\" --mode gateway"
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
