@echo off
setlocal
if not defined FFMPEG if exist "%~dp0ffmpeg.exe" set "FFMPEG=%~dp0ffmpeg.exe"
if not defined FFMPEG if exist "%~dp0.venv\ffmpeg-path.txt" set /p FFMPEG=<"%~dp0.venv\ffmpeg-path.txt"
set "PY=%~dp0.venv\Scripts\python.exe"
set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=python"
if not exist "%PYW%" set "PYW=pythonw"
rem With arguments run the CLI in this console; without, start the browser workbench via pythonw.
if not "%~1"=="" (
    "%PY%" "%~dp0src\harmonica.py" %*
    exit /b %errorlevel%
)
start "" "%PYW%" "%~dp0src\harmonica.py"
exit /b 0
