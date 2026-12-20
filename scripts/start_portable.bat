@echo off
setlocal
set "APP_DIR=%~dp0"
if not exist "%APP_DIR%TeacherHelper.exe" (
  echo TeacherHelper.exe was not found next to this launcher.
  echo Extract the whole portable folder before starting the app.
  pause
  exit /b 1
)
start "" "%APP_DIR%TeacherHelper.exe" %*
exit /b 0
