@echo off
setlocal DisableDelayedExpansion
set "VOCALIS_PYTHONW=%~dp0runtime\python\pythonw.exe"
if not exist "%VOCALIS_PYTHONW%" set "VOCALIS_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%VOCALIS_PYTHONW%" (
    echo Vocalis Studio application Python is missing.
    echo Use a complete application build or prepare the application environment first.
    exit /b 1
)
start "" "%VOCALIS_PYTHONW%" "%~dp0main.py" %*
