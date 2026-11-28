@echo off
cd /d "%~dp0"
if not exist pyenv (
  echo Pehle setup_and_backtest.bat ek baar chalao.
  pause
  exit /b 1
)
call pyenv\Scripts\activate.bat
python -c "import streamlit" 2>NUL || (echo Streamlit install ho raha hai... & python -m pip install -q streamlit)
echo Browser me control panel khul raha hai. Band karne ke liye ye window band karo.
python -m streamlit run app.py
pause
