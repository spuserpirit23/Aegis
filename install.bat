@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem Aegis installer for Windows. Creates .venv and installs Aegis (editable)
rem with the desktop extras: language detection, voice, dev tools.
rem   install.bat            desktop install
rem   install.bat --slm      also local models (llama-cpp-python; needs a wheel
rem                          or Visual Studio Build Tools)
rem   install.bat --local    also the on-device emotion classifier (several GB)
rem   install.bat --robot    also pyserial, for a real rover's motor controller

set "EXTRAS=desktop"
for %%A in (%*) do (
    if /i "%%~A"=="--slm" set "EXTRAS=!EXTRAS!,slm"
    if /i "%%~A"=="--local" set "EXTRAS=!EXTRAS!,emotion-local"
    if /i "%%~A"=="--robot" set "EXTRAS=!EXTRAS!,robot"
)

set "PY="
where py >nul 2>nul && py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Python 3.11 was not found. Install it from https://www.python.org/downloads/ and re-run.
    goto :fail
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment with %PY% ...
    %PY% -m venv .venv || goto :fail
)

".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
".venv\Scripts\python.exe" -m pip install -e ".[%EXTRAS%]" || goto :fail

if not exist ".env" (
    copy /y ".env.example" ".env" >nul
    echo Created .env from .env.example. Add GEMINI_API_KEY there for cloud replies ^(optional^).
)

echo.
".venv\Scripts\python.exe" -m core.cli doctor
echo.
echo Install complete. Start with run_ui.bat (UI), run.bat (terminal), or:
echo     aegis start            aegis start -e rover --cli     aegis doctor
echo Local models: aegis models fetch   (after install.bat --slm)
endlocal
exit /b 0

:fail
echo Installation failed.
pause
exit /b 1
