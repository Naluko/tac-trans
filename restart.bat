@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PS_EXE=powershell"
where pwsh >nul 2>&1
if not errorlevel 1 set "PS_EXE=pwsh"

"%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0restart.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [TacTrans] 重启遇到错误 (退出码 %EXIT_CODE%^)，请查看上方提示信息。
    pause
)
exit /b %EXIT_CODE%
