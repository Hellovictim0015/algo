@echo off
cd /d "%~dp0"
if not exist .env (
  copy /Y env_template.txt .env >nul
  echo .env file bana di hai. Notepad me chaaron values bharo, SAVE karo, Notepad band karo.
  notepad .env
)
findstr /R /C:"=$" .env >nul && (
  echo .env me koi value khaali hai. Pehle chaaron values bharo, phir dobara chalao.
  notepad .env
  pause
  exit /b 1
)
if not exist pyenv (
  echo Python virtual env bana raha hoon...
  py -m venv pyenv || python -m venv pyenv
)
call pyenv\Scripts\activate.bat
echo Libraries install ho rahi hain...
python -m pip install -q --upgrade pip
python -m pip install -q smartapi-python pyotp pandas requests logzero websocket-client tzdata
echo.
echo Backtest chal raha hai (1-min data, thoda time lagega)...
python rsi_algo_angel.py backtest 2026-10-01 2026-11-27
echo.
pause
