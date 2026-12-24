@echo off
cd /d "%~dp0python_data_report"
python web.py --open
if errorlevel 1 pause
