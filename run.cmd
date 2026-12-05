@echo off
setlocal
if not defined FFMPEG if exist "%~dp0ffmpeg.exe" set "FFMPEG=%~dp0ffmpeg.exe"
if not defined FFMPEG if exist "%~dp0.venv\ffmpeg-path.txt" set /p FFMPEG=<"%~dp0.venv\ffmpeg-path.txt"
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%~dp0harmonica.py" %*
) else (
    python "%~dp0harmonica.py" %*
)
exit /b %errorlevel%
