@echo off
chcp 65001 >nul
setlocal

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-msix.ps1"
set "RC=%ERRORLEVEL%"

if /i not "%~1"=="/nopause" pause
exit /b %RC%
