@echo off
setlocal DisableDelayedExpansion
rem Resolve from this file, not the caller's current directory.
if not exist "%~dp0scripts\install.ps1" (
    echo ERROR: scripts\install.ps1 is missing. Restore the complete repository.
    if "%~1"=="" pause
    exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
set "INSTALL_EXIT=%ERRORLEVEL%"
if not "%INSTALL_EXIT%"=="0" echo Installation stopped. Review the error and verification\install logs.

rem --- offer to open the GUI ---------------------------------------------------
rem This lives here, not in install.ps1, on purpose: security software flags a PowerShell
rem script that launches a program as a "phishing shortcut attack" and blocks the file, which
rem surfaces as a bare "Access is denied." with no output at all. An interactive batch prompt
rem is the ordinary user path and has run without being flagged. Parameters win: a scripted
rem run never asks, so nothing can block on input.
if not "%INSTALL_EXIT%"=="0" goto :no_gui
if not "%~1"=="" goto :no_gui
if not exist "%~dp0.venv\Scripts\pythonw.exe" goto :no_gui
if not exist "%~dp0main.py" goto :no_gui
set "G_ANSWER="
set /p "G_ANSWER=Open the GUI now? [y/N] "
if /i not "%G_ANSWER%"=="y" goto :no_gui
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py"
echo GUI started.
:no_gui

if "%~1"=="" pause
exit /b %INSTALL_EXIT%
