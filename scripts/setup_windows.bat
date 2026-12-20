@echo off
setlocal
py -3.12 -m venv .venv
if errorlevel 1 py -3 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
if not exist .env copy .env.example .env
if not exist data mkdir data
echo.
echo Setup complete. Edit .env, then run scripts\migrate_windows.bat
echo Create admin using POST /api/v1/auth/bootstrap with X-Setup-Key.
pause
