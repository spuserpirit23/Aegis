@echo off
rem Run the `aegis` command with the project's virtual environment.
rem   aegis start | stop | status | doctor | config | logs | embodiments | plugins
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Aegis virtual environment not found. Run install.bat first.
    exit /b 1
)
".venv\Scripts\python.exe" -m core.cli %*
