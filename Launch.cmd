@echo off
setlocal
pushd "%~dp0"
set "PYTHONPATH=%~dp0"

set "PY_EXE="
if exist "%~dp0.venv\Scripts\python.exe" set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not defined PY_EXE (
  for /f "delims=" %%I in ('where python 2^>nul') do (
    if not defined PY_EXE set "PY_EXE=%%I"
  )
)
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"

if not defined PY_EXE (
  echo [Design Agent 5.0] Python 3.10+ not found. Please install Python or create .venv first.
  pause
  popd
  exit /b 1
)

"%PY_EXE%" -m backend.launcher %*
if errorlevel 1 pause
popd
