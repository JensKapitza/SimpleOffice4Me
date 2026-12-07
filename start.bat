@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
set "CHECK_SYSTEM=0"
cd /d "%ROOT%"

set "PYTHON=python"
rem Existing venvs are validated directly and never probe bootstrap launchers.
if exist ".venv\Scripts\python.exe" goto :launcher_ready
setlocal EnableDelayedExpansion
where py >nul 2>nul
if !errorlevel!==0 (
  for %%V in (3.14 3.13 3.12 3.11) do (
    if not defined SUPPORTED_PYTHON (
      py -%%V simpleoffice_runtime_support.py >nul 2>nul
      if not errorlevel 1 set "SUPPORTED_PYTHON=py -%%V"
    )
  )
)
if defined SUPPORTED_PYTHON (set "SELECTED_PYTHON=!SUPPORTED_PYTHON!") else (set "SELECTED_PYTHON=python")
for /f "delims=" %%P in ("!SELECTED_PYTHON!") do endlocal & set "PYTHON=%%~P"
:launcher_ready

if /I "%~1"=="mini-services" goto :control
if /I "%~1"=="status" goto :control
if /I "%~1"=="stop" goto :control
if /I "%~1"=="restart" goto :control
if /I "%~1"=="demo" goto :contextflow_demo

call :parse_args %*
if errorlevel 1 exit /b %errorlevel%
rem Help only prints and never continues into venv bootstrap or setup.
if "%HELP_REQUESTED%"=="1" exit /b 0
if "%CHECK_SYSTEM%"=="1" goto :check_system

rem A supported existing venv takes precedence over the launcher's newest Python.
if exist ".venv\Scripts\python.exe" goto :validate_venv
%PYTHON% "%ROOT%simpleoffice_runtime_support.py"
if errorlevel 1 goto :python_error
%PYTHON% -m venv ".venv"
if errorlevel 1 goto :python_error

:validate_venv

".venv\Scripts\python.exe" "%ROOT%simpleoffice_runtime_support.py"
if errorlevel 1 goto :python_error

call ".venv\Scripts\activate.bat"
rem Check the current checkout, not just potentially stale installed metadata.
rem A prepared venv needs no package index; outdated dependencies use the repair path.
python "%ROOT%tools\check_start_requirements.py" >nul 2>nul
if errorlevel 1 goto :install_project
python -c "import paramiko, invoke" >nul 2>nul
if errorlevel 1 goto :install_project
python -m pip check >nul 2>nul
if not errorlevel 1 goto :project_ready

:install_project
python -m pip install --disable-pip-version-check --editable "%ROOT%[sftp]"
if errorlevel 1 goto :install_error

:project_ready
if not "%SIMPLEOFFICE_OCR_INSTALL%"=="0" (
  python -c "import rapidocr, onnxruntime" >nul 2>nul
  if errorlevel 1 (
    echo Installiere RapidOCR und ONNX Runtime in der Projekt-venv ...
    python -m pip install --disable-pip-version-check --only-binary=:all: "rapidocr==3.10.0" "onnxruntime==1.32.0"
    if errorlevel 1 echo WARNUNG: RapidOCR/ONNX Runtime konnten nicht installiert werden; Tesseract bleibt verfuegbar.
    python -c "import rapidocr, onnxruntime" >nul 2>nul
    if errorlevel 1 echo WARNUNG: RapidOCR/ONNX Runtime lassen sich in der Projekt-venv nicht importieren.
  )
)
if not "%SIMPLEOFFICE_PIPER_INSTALL%"=="0" (
  python -c "import shutil; raise SystemExit(0 if shutil.which('piper') else 1)" >nul 2>nul
  if errorlevel 1 (
    echo Installiere Piper als fertiges Wheel in der Projekt-venv ...
    python -m pip install --disable-pip-version-check --only-binary=:all: "piper-tts==1.8.0"
    if errorlevel 1 echo WARNUNG: Piper konnte nicht installiert werden; Vorlesen bleibt deaktiviert.
    python -c "import shutil; raise SystemExit(0 if shutil.which('piper') else 1)" >nul 2>nul
    if errorlevel 1 echo WARNUNG: Piper wurde installiert, aber die CLI ist nicht verfuegbar.
  )
)
python "%ROOT%tools\install_invoice_validator.py"
python "%ROOT%tools\install_xrechnung_validator.py"
python -m tools.launcher start
exit /b %errorlevel%

:control
rem Lifecycle operations use existing Python and never run pip/setup.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m tools.launcher %*
) else (
  %PYTHON% -m tools.launcher %*
)
exit /b %errorlevel%

:contextflow_demo
rem ContextFlow demo uses the existing venv and never touches production data.
if exist ".venv\Scripts\python.exe" goto :contextflow_run
echo Demo braucht die Projektumgebung. Bitte zuerst einmalig start.bat ohne demo ausfuehren.
exit /b 1
:contextflow_run
rem Fail clearly if this checkout's venv is unsupported or incomplete.
".venv\Scripts\python.exe" "%ROOT%simpleoffice_runtime_support.py"
if errorlevel 1 goto :demo_python_error
".venv\Scripts\python.exe" -c "import flask; from PIL import Image" >nul 2>nul
if errorlevel 1 goto :demo_dependency_error
shift
".venv\Scripts\python.exe" "%ROOT%tools\contextflow_demo.py" %1 %2 %3 %4 %5 %6 %7 %8 %9
exit /b %errorlevel%

:parse_args
if "%~1"=="" exit /b 0
if /I "%~1"=="--google-json" goto :google_json
if /I "%~1"=="--public-url" goto :public_url
if /I "%~1"=="--google-redirect-uri" goto :google_redirect_uri
if /I "%~1"=="--secret-key-file" goto :secret_key_file
if /I "%~1"=="--trusted-proxy-hops" goto :trusted_proxy_hops
if /I "%~1"=="--host" goto :host
if /I "%~1"=="--port" goto :port
if /I "%~1"=="--threads" goto :threads
if /I "%~1"=="--channel-timeout" goto :channel_timeout
if /I "%~1"=="--reindex-osm" goto :reindex_osm
if /I "%~1"=="--check-system" goto :request_system_check
if /I "%~1"=="--help" goto :help
if /I "%~1"=="-h" goto :help
echo Unbekannte Option: %~1
call :help
exit /b 2

:google_json
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_GOOGLE_CREDENTIALS_FILE=%~2"
shift
shift
goto :parse_args

:public_url
if "%~2"=="" goto :missing_value
echo %~2| findstr /B /I "https://" >nul || (echo --public-url muss mit https:// beginnen.& exit /b 2)
set "PUBLIC_URL=%~2"
call set "LAST_CHAR=%%PUBLIC_URL:~-1%%"
if "%LAST_CHAR%"=="/" call set "PUBLIC_URL=%%PUBLIC_URL:~0,-1%%"
set "SIMPLEOFFICE_GOOGLE_REDIRECT_URI=%PUBLIC_URL%/auth/google/callback"
shift
shift
goto :parse_args

:google_redirect_uri
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_GOOGLE_REDIRECT_URI=%~2"
shift
shift
goto :parse_args

:secret_key_file
if "%~2"=="" goto :missing_value
if not exist "%~2" (echo Session-Schluesseldatei fehlt: %~2& exit /b 2)
set /p SIMPLEOFFICE_SECRET_KEY=<"%~2"
if not defined SIMPLEOFFICE_SECRET_KEY (echo Session-Schluesseldatei ist leer: %~2& exit /b 2)
shift
shift
goto :parse_args

:trusted_proxy_hops
if "%~2"=="" goto :missing_value
echo %~2| findstr /R "^[0-9][0-9]*$" >nul || (echo Proxy-Anzahl muss eine ganze Zahl sein.& exit /b 2)
set "SIMPLEOFFICE_TRUSTED_PROXY_HOPS=%~2"
shift
shift
goto :parse_args

:host
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_HOST=%~2"
shift
shift
goto :parse_args

:port
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_PORT=%~2"
shift
shift
goto :parse_args

:threads
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_WSGI_THREADS=%~2"
shift
shift
goto :parse_args

:channel_timeout
if "%~2"=="" goto :missing_value
set "SIMPLEOFFICE_WSGI_CHANNEL_TIMEOUT=%~2"
shift
shift
goto :parse_args

:reindex_osm
set "SIMPLEOFFICE_OSM_REINDEX_ON_START=1"
shift
goto :parse_args

:request_system_check
set "CHECK_SYSTEM=1"
shift
goto :parse_args

:check_system
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
%PYTHON% "%ROOT%simpleoffice_runtime_support.py"
if errorlevel 1 goto :python_error
%PYTHON% "%ROOT%tools\system_requirements.py"
exit /b %errorlevel%

:missing_value
echo Option %~1 benoetigt einen Wert.
exit /b 2

:help
set "HELP_REQUESTED=1"
echo SimpleOffice4Me starten
echo.
echo Befehle:
echo   demo                        ContextFlow-Demo starten ^(lokal, synthetisch, 127.0.0.1^)
echo.
echo Optionen:
echo   --google-json DATEI         Google OAuth JSON-Datei ^(Web-Anwendung^)
echo   --public-url URL            Oeffentliche HTTPS-Basis-URL; ueberschreibt JSON-Callback
echo   --google-redirect-uri URL   Vollstaendige Google OAuth Callback-URL
echo   --secret-key-file DATEI     Datei mit dauerhaftem Session-Schluessel
echo   --trusted-proxy-hops ANZAHL Anzahl vertrauenswuerdiger Reverse-Proxies
echo   --host ADRESSE              Bind-Adresse ^(Standard: 127.0.0.1^)
echo   --port PORT                 HTTP-Port aus Ersteinrichtung ueberschreiben
echo   --threads ANZAHL            Waitress-Worker-Threads ^(Standard: 4^)
echo   --channel-timeout SEKUNDEN  Leerlaufzeit einer Verbindung ^(Standard: 120^)
echo   --reindex-osm               OSM-Index aus vorhandenem Download neu aufbauen
echo   --check-system              Systemwerkzeuge pruefen, ohne Serverstart
echo   --help                      Diese Hilfe anzeigen
echo.
echo Beispiel:
echo   start.bat --google-json C:\simpleoffice\google-oauth.json --trusted-proxy-hops 1
echo   start.bat demo --port 5088
exit /b 0

:python_error
echo CPython 3.11 bis 3.14 wurde nicht gefunden oder konnte keine virtuelle Umgebung erstellen.
exit /b 1

:demo_python_error
echo Die Projektumgebung nutzt kein produktiv freigegebenes CPython 3.11 bis 3.14.
echo Bitte start.bat ohne demo ausfuehren und danach start.bat demo wiederholen.
exit /b 1

:demo_dependency_error
echo Flask oder Pillow fehlt in der Projektumgebung.
echo Bitte start.bat ohne demo ausfuehren und danach start.bat demo wiederholen.
exit /b 1

:install_error
echo Die Python-Abhaengigkeiten inklusive SFTP konnten nicht installiert werden.
exit /b 1
