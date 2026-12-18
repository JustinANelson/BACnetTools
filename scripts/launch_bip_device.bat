@echo off
cd /d "%~dp0.."
set PYTHONPATH=src
python -m bacnet_tools ip device --sim-peers --open
if errorlevel 1 pause
