@echo off
setlocal EnableExtensions
chcp 65001 >nul

net session >nul 2>&1
if not "%errorlevel%"=="0" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
  exit /b
)

for %%I in ("%~dp0.") do set "ROOT=%%~fI"
for %%I in ("%ROOT%\..") do set "REPO_ROOT=%%~fI"

set "NSSM=%SPIDER_NSSM%"
if not defined NSSM set "NSSM=%REPO_ROOT%\nssm-2.24\win64\nssm.exe"
if not exist "%NSSM%" set "NSSM=%REPO_ROOT%\nssm-2.24\win32\nssm.exe"
if not exist "%NSSM%" (
  for /f "delims=" %%I in ('where nssm.exe 2^>nul') do if not defined NSSM_FOUND set "NSSM=%%~fI" & set "NSSM_FOUND=1"
)

set "SERVICE=%SPIDER_CLUSTER_SERVICE%"
if not defined SERVICE set "SERVICE=SpiderRunnerCluster"
set "INSTALLER=%ROOT%\install_cluster_watchdog_nssm.ps1"

if not exist "%INSTALLER%" (
  echo [ERROR] Missing installer: %INSTALLER%
  exit /b 1
)

set "ACTION=%~1"
if not defined ACTION set "ACTION=install"

if /I "%ACTION%"=="install" goto install
if /I "%ACTION%"=="install-nostart" goto install_nostart
if /I "%ACTION%"=="start" goto start
if /I "%ACTION%"=="stop" goto stop
if /I "%ACTION%"=="restart" goto restart
if /I "%ACTION%"=="status" goto status
if /I "%ACTION%"=="remove" goto remove

echo Usage: %~n0 [install^|install-nostart^|start^|stop^|restart^|status^|remove]
exit /b 1

:install
powershell -NoProfile -ExecutionPolicy Bypass -File "%INSTALLER%" -StartNow
exit /b %errorlevel%

:install_nostart
powershell -NoProfile -ExecutionPolicy Bypass -File "%INSTALLER%" -NoAutoStart
exit /b %errorlevel%

:start
if not exist "%NSSM%" (
  echo [ERROR] nssm.exe not found.
  exit /b 1
)
"%NSSM%" start "%SERVICE%"
exit /b %errorlevel%

:stop
if not exist "%NSSM%" (
  echo [ERROR] nssm.exe not found.
  exit /b 1
)
"%NSSM%" stop "%SERVICE%"
exit /b %errorlevel%

:restart
if not exist "%NSSM%" (
  echo [ERROR] nssm.exe not found.
  exit /b 1
)
"%NSSM%" restart "%SERVICE%"
exit /b %errorlevel%

:status
if not exist "%NSSM%" (
  echo [ERROR] nssm.exe not found.
  exit /b 1
)
"%NSSM%" status "%SERVICE%"
exit /b %errorlevel%

:remove
powershell -NoProfile -ExecutionPolicy Bypass -File "%INSTALLER%" -Remove
exit /b %errorlevel%
