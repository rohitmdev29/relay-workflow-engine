@echo off
setlocal
cd /d "%~dp0.."
set "ROOT=%CD%"
if not exist .venv\Scripts\python.exe (
  echo Run scripts\setup_windows.bat first.
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat
if not exist .env copy .env.example .env
alembic upgrade head
if errorlevel 1 (
  echo Migration failed. Check DATABASE_URL and database availability.
  pause
  exit /b 1
)
start "Relay Mock World" cmd /k "cd /d ""%ROOT%"" && call .venv\Scripts\activate.bat && python devtools\mock_world.py --port 9210"
start "Relay FastAPI" cmd /k "cd /d ""%ROOT%"" && call .venv\Scripts\activate.bat && uvicorn app.main:app --reload --host 127.0.0.1 --port 8080"
start "Relay Worker" cmd /k "cd /d ""%ROOT%"" && call .venv\Scripts\activate.bat && python -m app.worker"
echo Started mock world, FastAPI and worker in separate terminals.
echo Console: http://127.0.0.1:8080/console  Swagger: http://127.0.0.1:8080/docs
pause
