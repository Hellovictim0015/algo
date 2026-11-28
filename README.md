# algo — RSI 60/40 Options Algo (Angel One)

RSI(14) on NIFTY / SENSEX 5-min **spot** chart. CALL alert when RSI crosses above 60, PUT alert when it crosses below 40.
Entry on break of the alert candle high/low, order on the 1-step OTM option. SL = alert candle low/high (max 15 pts),
SL to cost at +20, then +5 SL for every +5. Entries 09:15–15:10, square off 15:13.

| File | What |
|---|---|
| `rsi_algo_angel.py` | Algo: `backtest FROM TO`, `paper`, `live` |
| `app.py` | Control panel (Streamlit): settings, backtest, start / pause / stop |
| `setup_vps.sh` | One-shot VPS install (Python, libraries, panel as a service on port 8501) |
| `setup_and_backtest.bat`, `run_ui.bat`, `paper_mode.bat` | Windows helpers |
| `env_template.txt` | Copy to `.env` and fill (never commit `.env`) |

Live orders work only from the static IP registered in the SmartAPI app.
