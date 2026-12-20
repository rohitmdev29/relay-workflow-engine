@echo off
cd /d "%~dp0.."
call .venv\Scripts\activate.bat
alembic upgrade head
if errorlevel 1 pause
