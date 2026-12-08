@echo off
REM ======================================================================
REM   Who's this?   -   by MR_hooosh
REM   Double-click this file to start everything on Windows.
REM
REM   Written with CRLF line endings and a flat goto-based flow on purpose:
REM   cmd.exe mis-parses LF-only files, and deeply nested if-blocks with
REM   delayed expansion are the classic way a .bat dies silently.
REM ======================================================================
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

if "%FF_PORT%"=="" set "FF_PORT=8000"
set "URL=http://127.0.0.1:%FF_PORT%"
set "VENVPY=.venv\Scripts\python.exe"

title Who's this?  -  by MR_hooosh
cls
echo.
echo      *---*
echo     /  o  \      Who's this?
echo    *-------*
echo.
echo     face search that runs entirely on your machine
echo     by MR_hooosh
echo.

REM ---------------------------------------------------------------- Python
call :find_python
if defined PY goto have_python

echo   Python 3.10 or newer was not found on this PC.
echo.
set "INSTALL=y"
set /p "INSTALL=  Install it now automatically? [Y/n] "
if /i "!INSTALL!"=="n" goto no_python

echo.
echo   Installing Python. This downloads about 25 MB and takes a few minutes.
echo.
where winget >nul 2>&1
if errorlevel 1 goto install_via_download

echo   Installing via winget...
winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
goto after_install

:install_via_download
echo   winget not available - downloading from python.org...
set "PYEXE=%TEMP%\whos-this-python.exe"
set "PYURL=https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri '%PYURL%' -OutFile '%PYEXE%' -UseBasicParsing } catch { exit 1 }"
if not exist "%PYEXE%" goto no_python
echo   Running the installer ^(per-user, no admin needed^)...
"%PYEXE%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1
del "%PYEXE%" >nul 2>&1

:after_install
call :find_python
if defined PY goto have_python
echo.
echo   Python was installed, but this window cannot see it yet.
echo   Close this window and double-click START.bat again.
echo.
pause
exit /b 0

:have_python
for /f "delims=" %%v in ('%PY% -c "import sys,platform;print(sys.version.split()[0],platform.machine())" 2^>nul') do set "PYINFO=%%v"
if defined PYINFO echo   Python !PYINFO!
echo.

REM ----------------------------------------------------------- Environment
REM A .venv belongs to the machine that built it. A copied folder brings one
REM full of dead paths, so test that it actually runs instead of trusting it.
set "REBUILD=0"
if not exist "%VENVPY%" goto need_rebuild
REM Does the bundled environment actually run on this PC? Checked as its own
REM statement: "if cond command || set" binds the || in ways that differ
REM between Windows versions, and getting it wrong here skips the rebuild.
"%VENVPY%" -c "import sys" >nul 2>&1
if errorlevel 1 goto need_rebuild
goto check_libs

:need_rebuild
set "REBUILD=1"

if not exist ".venv" goto build_fresh
echo   ^> The bundled environment was built elsewhere - rebuilding it here.
rmdir /s /q .venv
goto do_build

:build_fresh
echo   ^> First run - building the Python environment.

:do_build
echo     This takes a few minutes, once. Leave this window open.
echo.
%PY% -m venv .venv
if not exist "%VENVPY%" goto no_venv
"%VENVPY%" -m pip install --upgrade pip -q
echo     Installing dependencies ^(this is the slow part^)...
"%VENVPY%" -m pip install -r requirements.txt
if errorlevel 1 goto no_deps
echo.
echo   Environment ready.
echo.

:check_libs
echo   ^> Checking the environment...
"%VENVPY%" -c "import numpy, cv2, onnxruntime, insightface, fastapi" >nul 2>&1
if not errorlevel 1 goto libs_ok
echo     Some libraries are missing - reinstalling.
"%VENVPY%" -m pip install -r requirements.txt
if errorlevel 1 goto no_deps

:libs_ok
REM GPU check. onnxruntime (CPU only) and onnxruntime-directml share one
REM import name; with both installed the CPU build usually wins and every
REM photo is processed on the CPU. That is the most common reason indexing
REM is slow on Windows, so repair it here instead of leaving it to the user.
"%VENVPY%" -c "import onnxruntime as o, sys; p=o.get_available_providers(); sys.exit(0 if ('DmlExecutionProvider' in p or 'CUDAExecutionProvider' in p) else 1)" >nul 2>&1
if not errorlevel 1 goto gpu_ok
echo     GPU support is not active - repairing ONNX Runtime ^(one time^)...
"%VENVPY%" -m pip uninstall -y onnxruntime onnxruntime-directml >nul 2>&1
"%VENVPY%" -m pip install -q onnxruntime-directml
"%VENVPY%" -c "import onnxruntime as o, sys; sys.exit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)" >nul 2>&1
if not errorlevel 1 goto gpu_ok
echo     No GPU backend could be enabled - running on the CPU ^(slower^).
echo     Open System check in the app for details.
"%VENVPY%" -c "import onnxruntime" >nul 2>&1
if errorlevel 1 "%VENVPY%" -m pip install -q onnxruntime

:gpu_ok
echo     ready
echo.

REM ------------------------------------------------------------------ Start
echo   ^> Starting  ^(first launch downloads the face models, ~280 MB, once^)
echo.
echo   Open at %URL%
echo   Keep this window open while you use the app.
echo   Press Ctrl+C here to stop it.
echo.
start "" "%URL%"
"%VENVPY%" -m uvicorn facefinder.server:app --host 127.0.0.1 --port %FF_PORT% --log-level warning
echo.
echo   Who's this? stopped.
pause
exit /b 0

REM ---------------------------------------------------------------- helpers
:find_python
REM The py launcher knows every install on the machine; ask it first, then
REM fall back to whatever "python" is on PATH.
set "PY="
for %%V in (3.13 3.12 3.11 3.10) do call :try_py %%V
if defined PY goto :eof
python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
goto :eof

:try_py
if defined PY goto :eof
py -%1 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -%1"
goto :eof

REM ------------------------------------------------------------------ exits
:no_python
echo.
echo   Cannot continue without Python.
echo   Install it from https://www.python.org/downloads/
echo   and tick "Add python.exe to PATH" during setup.
echo.
pause
exit /b 1

:no_venv
echo.
echo   Could not create the Python environment.
echo   Try installing Python again from https://www.python.org/downloads/
echo.
pause
exit /b 1

:no_deps
echo.
echo   Could not install the dependencies.
echo   Check the internet connection and try again.
echo.
pause
exit /b 1
