@echo off
cd /d "%~dp0"
python mai_trainer.py %*
if errorlevel 1 pause
