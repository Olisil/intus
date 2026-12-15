@echo off
rem Installs the Viztus Splats OFX plugin for DaVinci Resolve. Right-click > Run as administrator if it does not ask by itself.
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
tasklist /FI "IMAGENAME eq Resolve.exe" 2>nul | find /I "Resolve.exe" >nul
if %errorlevel%==0 (
  echo Close DaVinci Resolve first, then run this again.
  pause
  exit /b
)
set DEST=%CommonProgramFiles%\OFX\Plugins
if not exist "%DEST%" mkdir "%DEST%"
xcopy /E /I /Y "%~dp0ViztusSplats.ofx.bundle" "%DEST%\ViztusSplats.ofx.bundle" >nul
echo Installed to %DEST%\ViztusSplats.ofx.bundle
echo Restart DaVinci Resolve. The plugin is in Effects > OpenFX > Viztus (Viztus Splats).
pause
