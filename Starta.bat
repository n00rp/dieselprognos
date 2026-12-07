@echo off
rem Startar veckopris-appen. Dubbelklicka på den här filen.
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Förbereder första start, det tar en minut...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if errorlevel 1 goto :nopython
)

rem Installera paketen igen bara när requirements.txt har ändrats.
set "REQHASH="
for /f "delims=" %%h in ('certutil -hashfile requirements.txt SHA256 ^| findstr /v ":"') do (
    set "REQHASH=%%h"
    goto :gothash
)
:gothash
set "OLDHASH="
if exist ".venv\req.sha256" set /p OLDHASH=<".venv\req.sha256"
set "INSTALL="
if not exist ".venv\req.sha256" set "INSTALL=1"
if "%REQHASH%"=="" set "INSTALL=1"
if not "%REQHASH%"=="%OLDHASH%" set "INSTALL=1"
if defined INSTALL (
    echo Installerar paket...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
    if errorlevel 1 goto :fail
    >".venv\req.sha256" echo %REQHASH%
)

".venv\Scripts\python.exe" app.py
if errorlevel 1 goto :fail
exit /b 0

:nopython
echo.
echo Hittade inte Python. Installera Python 3.11 eller senare fran https://www.python.org/downloads/
echo och kryssa i "Add python.exe to PATH" under installationen. Starta sedan den har filen igen.
pause
exit /b 1

:fail
echo.
echo Något gick fel - se meddelandet ovan.
pause
exit /b 1
