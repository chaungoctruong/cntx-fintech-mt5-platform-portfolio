@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0WEEKLY_RECYCLE_15_SLOTS.ps1"
