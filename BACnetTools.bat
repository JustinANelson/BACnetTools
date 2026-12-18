@echo off
cd /d "%~dp0"
set PYTHONPATH=src
set PY=
if exist ".\python\python.exe" (
  set "PY=.\python\python.exe"
) else (
  where py >nul 2>&1
  if not errorlevel 1 (
    set "PY=py -3"
  ) else (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
  )
)
if not defined PY (
  echo ERROR: Python 3 was not found. Install Python 3 or place an embeddable Python runtime in ".\python\".
  pause
  exit /b 1
)
%PY% -m bacnet_tools ui --open
if errorlevel 1 pause
