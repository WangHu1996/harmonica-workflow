@echo off
setlocal
set "PY=%~dp0.venv\Scripts\python.exe"
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=python"
if not exist "%PYW%" set "PYW=pythonw"
rem Double-click or drop a song folder to use the desktop workbench without a console.
if "%~1"=="" (
    start "" "%PYW%" "%~dp0src\harmonica.py"
    exit /b
)
if "%~2"=="" if exist "%~f1\." (
    start "" "%PYW%" "%~dp0src\harmonica.py" "%~f1"
    exit /b
)
"%PY%" "%~dp0src\harmonica.py" %*
exit /b %errorlevel%
