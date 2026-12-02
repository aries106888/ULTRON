@echo off
title ULTRON AI SYSTEM
cd /d "%~dp0"
echo ======================================================================
echo                 STARTING ULTRON AI SYSTEM
echo ======================================================================
call .\venv\Scripts\activate.bat
python main.py
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Ultron exited with error code %ERRORLEVEL%.
    pause
)
