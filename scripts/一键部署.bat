@echo off
setlocal
cd /d "%~dp0.."

set "PWSH="
where pwsh.exe >nul 2>&1 && set "PWSH=pwsh.exe"
if not defined PWSH (
  where powershell.exe >nul 2>&1 && set "PWSH=powershell.exe"
)
if not defined PWSH (
  echo [ERROR] PowerShell not found. Install PowerShell 7 from https://aka.ms/powershell
  pause
  exit /b 1
)

echo.
echo  TeacherHelper 一键部署
echo  ------------------------------
"%PWSH%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [OK] 部署完成。
) else (
  echo [ERROR] 部署失败，退出码 %RC%。请查看上面的输出。
)
echo.
pause
exit /b %RC%
