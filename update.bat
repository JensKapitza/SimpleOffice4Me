@echo off
setlocal EnableExtensions
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "UPDATER_PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%UPDATER_PYTHON%" set "UPDATER_PYTHON=python"
set "WAS_RUNNING=0"
"%UPDATER_PYTHON%" "%ROOT%tools\service_control.py" status --strict >nul 2>nul
set "SERVICE_STATUS=%ERRORLEVEL%"
if "%SERVICE_STATUS%"=="3" goto apply_update
if not "%SERVICE_STATUS%"=="0" (
  echo Update abgebrochen: Dienststatus unbekannt ^(Status %SERVICE_STATUS%^). >&2
  exit /b 1
)
set "WAS_RUNNING=1"
call "%ROOT%stop.bat" --strict
if errorlevel 1 exit /b %errorlevel%
"%UPDATER_PYTHON%" "%ROOT%tools\service_control.py" status --strict >nul 2>nul
set "SERVICE_STATUS=%ERRORLEVEL%"
if not "%SERVICE_STATUS%"=="3" (
  echo Update abgebrochen: Dienststopp nicht sicher bestaetigt ^(Status %SERVICE_STATUS%^). >&2
  exit /b 1
)
:apply_update
"%UPDATER_PYTHON%" "%ROOT%tools\release_updater.py" --root "%ROOT%"
if errorlevel 1 exit /b %errorlevel%
if not "%WAS_RUNNING%"=="1" goto stopped
call "%ROOT%start.bat" %*
exit /b %errorlevel%
:stopped
echo Update abgeschlossen. SimpleOffice4Me war vorher gestoppt und bleibt gestoppt.
exit /b 0
