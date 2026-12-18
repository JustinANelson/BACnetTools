@echo off
cd /d "%~dp0.."
set PYTHONPATH=src
python -m bacnet_tools mstp device --sim-peers --mac 120 --open
if errorlevel 1 pause
