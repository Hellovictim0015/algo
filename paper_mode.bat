@echo off
cd /d "%~dp0"
call pyenv\Scripts\activate.bat
echo PAPER mode: live market, koi asli order nahi lagega. Band karne ke liye Ctrl+C.
python rsi_algo_angel.py paper
pause
