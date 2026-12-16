@echo off
rem Starts the whole local stack. Options are listed in scripts\start-dev.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-dev.ps1" %*
