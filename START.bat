@echo off
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Please install Python from https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".env" (
  echo Creating .env with default local settings...
  py -c "import secrets,pathlib; t=pathlib.Path('.env.example').read_text(encoding='utf-8'); t=t.replace('use-a-long-random-secret-here', secrets.token_urlsafe(48)).replace('set-a-strong-unique-password','admin1234'); t='\n'.join(l if not l.startswith(('SUPABASE_','SMTP_')) else '# '+l for l in t.splitlines()); pathlib.Path('.env').write_text(t+'\n', encoding='utf-8')"
)

echo Installing packages (first run may take a few minutes)...
py -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo Package install failed. Please screenshot this window.
  pause
  exit /b 1
)

start "CGU Public 5000" cmd /k py app.py
timeout /t 3 >nul
start "CGU Admin 5001" cmd /k py admin_app.py
echo Waiting for the websites to connect to the cloud database...
timeout /t 15 >nul
start "" http://127.0.0.1:5000
start "" http://127.0.0.1:5001
