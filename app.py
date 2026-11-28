"""
RSI Algo — Control Panel (Streamlit)
Run:  streamlit run app.py      (or double-click run_ui.bat)
Settings are saved to settings.json. A running paper/live algo picks up changes within a second.
"""
import json
import os
import signal
import subprocess
import sys
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

import rsi_algo_angel as A

st.set_page_config(page_title="RSI Algo — Deepak", page_icon="📈", layout="wide")
st.title("📈 RSI 60/40 Options Algo")
st.caption("NIFTY & SENSEX · RSI on 5-min spot chart · orders on 1-step OTM options (Angel One)")

# ---- optional password (set APP_PASSWORD=... in .env — required when the panel runs on the VPS)
def _env_value(key):
    f = A.HERE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ.get(key)


_pw = _env_value("APP_PASSWORD")
if _pw and not st.session_state.get("auth"):
    entered = st.text_input("Password", type="password")
    if st.button("Login"):
        if entered == _pw:
            st.session_state["auth"] = True
            st.rerun()
        else:
            st.error("Wrong password")
    st.stop()

A.load_settings_file()
cur = A.current_settings()

tab_set, tab_bt, tab_live = st.tabs(["⚙️ Settings", "🧪 Backtest", "🟢 Today / Live"])

# ------------------------------------------------------------------ SETTINGS
with tab_set:
    st.subheader("Stop loss & Target")
    c1, c2, c3 = st.columns(3)
    max_sl = c1.number_input("Max stop loss (points)", 1.0, 500.0, float(cur["MAX_SL_POINTS"]), 1.0,
                             help="Initial SL = alert candle low/high, but never more than this from entry")
    be_at = c2.number_input("Minimum target → SL to cost at (points)", 1.0, 500.0, float(cur["BREAKEVEN_AT"]), 1.0,
                            help="When profit reaches this, SL moves to entry price (cost to cost)")
    step = c3.number_input("Trail step (points)", 1.0, 200.0, float(cur["TRAIL_STEP"]), 1.0,
                           help="After cost-to-cost, SL moves up by this much for every this-much extra profit")
    st.caption(f"Example: entry 100 → at +{be_at:g} SL = 100, at +{be_at + step:g} SL = {100 + step:g}, "
               f"at +{be_at + 2 * step:g} SL = {100 + 2 * step:g} …")

    c1, c2 = st.columns(2)
    candle_trail = c1.toggle("Trail SL with previous 5-min candle low/high", bool(cur["CANDLE_TRAIL"]))
    candle_after = c2.number_input("…start candle trail after profit of (points, 0 = from entry)", 0.0, 500.0,
                                   float(cur["CANDLE_TRAIL_AFTER"]), 1.0, disabled=not candle_trail)

    st.subheader("RSI & Entry")
    c1, c2, c3, c4 = st.columns(4)
    rsi_p = c1.number_input("RSI period", 2, 100, int(cur["RSI_PERIOD"]))
    rsi_up = c2.number_input("CALL alert: RSI crosses above", 50.0, 95.0, float(cur["RSI_UPPER"]), 1.0)
    rsi_lo = c3.number_input("PUT alert: RSI crosses below", 5.0, 50.0, float(cur["RSI_LOWER"]), 1.0)
    alert_valid = c4.number_input("Alert valid for N candles (0 = until next alert)", 0, 50,
                                  int(cur["ALERT_VALID_CANDLES"]))

    st.subheader("Timing & Size")
    c1, c2, c3, c4 = st.columns(4)
    t = lambda s: datetime.strptime(s, "%H:%M").time()
    e_start = c1.time_input("Entries from", t(cur["ENTRY_START"]), step=60)
    e_end = c2.time_input("No new entry after", t(cur["ENTRY_END"]), step=60)
    sq_off = c3.time_input("Square off all at", t(cur["SQUARE_OFF"]), step=60)
    max_tr = c4.number_input("Max trades / day / index (0 = no limit)", 0, 100, int(cur["MAX_TRADES_PER_DAY"]))

    c1, c2, c3, c4 = st.columns(4)
    lots_n = c1.number_input("NIFTY lots", 0, 100, int(cur["LOTS"]["NIFTY"]))
    lots_s = c2.number_input("SENSEX lots", 0, 100, int(cur["LOTS"]["SENSEX"]))
    sc_n = c3.number_input("NIFTY point multiplier", 0.1, 10.0, float(cur["POINT_SCALE"]["NIFTY"]), 0.5,
                           help="All SL/target/trail points are multiplied by this for NIFTY")
    sc_s = c4.number_input("SENSEX point multiplier", 0.1, 10.0, float(cur["POINT_SCALE"]["SENSEX"]), 0.5,
                           help="SENSEX moves ~3x NIFTY. 3 means SL 45 / cost-to-cost 60 / step 15")

    with st.expander("Backtest realism"):
        c1, c2, c3 = st.columns(3)
        cost_n = c1.number_input("NIFTY cost per trade (spot pts)", 0.0, 50.0, float(cur["COST_POINTS"]["NIFTY"]), 0.5)
        cost_s = c2.number_input("SENSEX cost per trade (spot pts)", 0.0, 100.0, float(cur["COST_POINTS"]["SENSEX"]), 0.5)
        pess = c3.toggle("Pessimistic (price hits SL side first inside each minute)", bool(cur["PESSIMISTIC_BACKTEST"]))

    if st.button("💾 Save settings", type="primary"):
        errs = []
        if not e_start < e_end <= sq_off:
            errs.append("Time order must be: entries from < no new entry after ≤ square off")
        if rsi_lo >= rsi_up:
            errs.append("PUT level must be below CALL level")
        if errs:
            for e in errs:
                st.error(e)
        else:
            A.save_settings_file({
                "MAX_SL_POINTS": max_sl, "BREAKEVEN_AT": be_at, "TRAIL_STEP": step,
                "CANDLE_TRAIL": candle_trail, "CANDLE_TRAIL_AFTER": candle_after,
                "RSI_PERIOD": int(rsi_p), "RSI_UPPER": rsi_up, "RSI_LOWER": rsi_lo,
                "ALERT_VALID_CANDLES": int(alert_valid), "MAX_TRADES_PER_DAY": int(max_tr),
                "ENTRY_START": e_start.strftime("%H:%M"), "ENTRY_END": e_end.strftime("%H:%M"),
                "SQUARE_OFF": sq_off.strftime("%H:%M"),
                "LOTS": {"NIFTY": int(lots_n), "SENSEX": int(lots_s)},
                "POINT_SCALE": {"NIFTY": sc_n, "SENSEX": sc_s},
                "COST_POINTS": {"NIFTY": cost_n, "SENSEX": cost_s},
                "PESSIMISTIC_BACKTEST": pess,
            })
            st.success("Saved. A running algo will use these settings from its next price tick.")

# ------------------------------------------------------------------ BACKTEST
with tab_bt:
    st.write("Uses the **saved** settings. First run downloads 1-min data from Angel (a few minutes); "
             "re-runs with other settings are instant.")
    c1, c2, c3 = st.columns([1, 1, 2])
    d_from = c1.date_input("From", date.today() - timedelta(days=60))
    d_to = c2.date_input("To", date.today() - timedelta(days=1))
    which = c3.multiselect("Index", list(A.INDICES), default=list(A.INDICES))

    if st.button("▶ Run backtest", type="primary", disabled=not which):
        A.load_settings_file()
        all_tr, api = [], None
        prog = st.progress(0.0)
        for i, name in enumerate(which):
            with st.spinner(f"{name}: loading data & simulating …"):
                try:
                    df1, api = A.get_1min(name, d_from, d_to, api)
                except SystemExit as ex:
                    st.error(f"Angel login failed: {ex}. Check .env")
                    st.stop()
                if df1.empty:
                    st.warning(f"No data for {name}")
                    continue
                all_tr += A.simulate(name, df1, d_from)
            prog.progress((i + 1) / len(which))
        st.session_state["bt"] = A.with_costs(all_tr)
        st.session_state["bt_label"] = f"{d_from} → {d_to} · settings: SL {A.MAX_SL_POINTS:g} / " \
                                       f"cost-to-cost {A.BREAKEVEN_AT:g} / step {A.TRAIL_STEP:g}"

    df = st.session_state.get("bt")
    if df is not None:
        st.caption(st.session_state.get("bt_label", ""))
        if df.empty:
            st.info("No trades.")
        else:
            for name in df["index"].unique():
                d = df[df["index"] == name]
                s = A.stats(d)
                st.markdown(f"#### {name}")
                m = st.columns(6)
                m[0].metric("Trades", s["trades"], f"CALL {s['calls']} / PUT {s['puts']}", delta_color="off")
                m[1].metric("Win rate", f"{s['win_rate']}%")
                m[2].metric("Net points", f"{s['net_points']:+}", f"gross {s['gross_points']:+}", delta_color="off")
                m[3].metric("Avg win / loss", f"{s['avg_win']:+} / {s['avg_loss']:+}")
                m[4].metric("Max drawdown", s["max_drawdown"])
                m[5].metric("Days green / red", f"{s['green_days']} / {s['red_days']}")
                by_side = d.groupby("side").points.agg(["count", "sum"]).rename(columns={"count": "trades", "sum": "net points"})
                c1, c2 = st.columns([3, 1])
                eq = d.set_index(pd.to_datetime(d.exit_time).dt.tz_localize(None)).points.cumsum().rename("equity (net pts)")
                c1.line_chart(eq)
                c2.dataframe(by_side.round(1))
            with st.expander("All trades"):
                st.dataframe(df, width="stretch", hide_index=True)
            st.download_button("⬇ Download trades CSV", df.to_csv(index=False), "backtest_trades.csv", "text/csv")
            st.caption("Points are SPOT points. Option P&L ≈ points × ~0.4–0.5 (delta) × lot size.")

# ------------------------------------------------------------------ LIVE
def _status():
    try:
        d = json.loads(A.STATUS_FILE.read_text())
        age = (datetime.now(A.IST).replace(tzinfo=None) - datetime.strptime(d["updated"], "%Y-%m-%d %H:%M:%S")).total_seconds()
        d["alive"] = d.get("state") != "stopped" and age < 20
        d["age"] = int(age)
        return d
    except Exception:
        return {"alive": False}


def _pid():
    try:
        return int(A.PID_FILE.read_text().strip())
    except Exception:
        return None


def _start(mode):
    A.STOP_FILE.unlink(missing_ok=True)
    A.STATUS_FILE.unlink(missing_ok=True)
    out = open(A.HERE / "algo_console.log", "a")
    kw = {"cwd": str(A.HERE), "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([sys.executable, str(A.HERE / "rsi_algo_angel.py"), mode], **kw)


def _force_kill(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception as ex:
        st.error(f"Could not kill: {ex}")
    A.PID_FILE.unlink(missing_ok=True)


with tab_live:
    @st.fragment(run_every="3s")
    def live_panel():
        stt, pid = _status(), _pid()
        running = stt.get("alive")
        starting = (not running) and pid is not None

        # ---------------- status
        if running:
            badge = "🔴 LIVE — REAL ORDERS" if stt["mode"] == "LIVE" else "🟡 PAPER (no real orders)"
            st.markdown(f"### {badge}")
            st.caption(f"{stt['state']} · updated {stt['age']}s ago · pid {stt['pid']}"
                       + (" · ⏸ new entries PAUSED" if stt.get("paused") else ""))
            cols = st.columns(len(stt.get("indices", {})) or 1)
            for c, (n, d) in zip(cols, stt.get("indices", {}).items()):
                with c.container(border=True):
                    st.markdown(f"**{n}** · spot {d['spot'] or '—'} · trades today {d['trades_today']}")
                    p = d.get("position")
                    if p:
                        live_pts = None
                        if d["spot"]:
                            live_pts = (d["spot"] - p["entry"]) if p["side"] == "CALL" else (p["entry"] - d["spot"])
                        st.success(f"{p['side']} {p['option'] or ''} since {p['since']}\n\n"
                                   f"Entry {p['entry']} · SL {p['sl']} · "
                                   f"now {live_pts:+.1f} pts · best {p['max_profit']:+.1f}" if live_pts is not None else
                                   f"{p['side']} entry {p['entry']} SL {p['sl']}")
                    elif d.get("alert"):
                        a = d["alert"]
                        st.info(f"Waiting: {a['side']} alert {a['at']} — entry on break of "
                                f"{a['high'] if a['side'] == 'CALL' else a['low']}")
                    else:
                        st.write("No position, no alert")
        elif starting:
            st.markdown("### ⏳ Starting … (logging in to Angel)")
        else:
            st.markdown("### ⚪ Algo is OFF")

        # ---------------- controls
        st.divider()
        if running or starting:
            c1, c2 = st.columns(2)
            paused = A.entries_paused()
            new_pause = c1.toggle("⏸ Pause NEW entries (open trade keeps its SL/trailing)", paused)
            if new_pause != paused:
                A.CONTROL_FILE.write_text(json.dumps({"pause_entries": new_pause}))
                st.rerun()
            if c2.button("⏹ STOP algo & square off all positions", type="primary"):
                A.STOP_FILE.write_text("stop")
                st.warning("Stop sent. Open positions will be squared off, then the algo exits.")
            with st.expander("Algo not responding?"):
                if pid and st.button(f"Force kill process {pid} (does NOT square off — check Angel app!)"):
                    _force_kill(pid)
                    st.rerun()
        else:
            c1, c2 = st.columns([1, 2])
            mode = c1.radio("Mode", ["paper", "live"], horizontal=True,
                            captions=["no real orders", "REAL orders"])
            ok = True
            if mode == "live":
                ok = c2.checkbox("I confirm: REAL orders on Deepak's Angel One account. "
                                 "Live works only from the VPS (registered static IP).")
            if c2.button(f"▶ Start {mode.upper()}", type="primary", disabled=not ok):
                _start(mode)
                st.success("Starting …")
                st.rerun()

    live_panel()

    st.divider()
    today = datetime.now(A.IST).date()
    if st.button("🔄 Refresh trades & log"):
        st.rerun()
    tf = A.HERE / f"trades_{today}.csv"
    if tf.exists():
        tdf = A.with_costs(pd.read_csv(tf).to_dict("records"))
        st.metric("Today net points", f"{tdf.points.sum():+.1f}", f"{len(tdf)} trades", delta_color="off")
        st.dataframe(tdf, width="stretch", hide_index=True)
    else:
        st.info("No trades today yet.")
    lf = A.HERE / f"algo_{today:%Y%m%d}.log"
    if lf.exists():
        lines = lf.read_text(errors="ignore").splitlines()[-60:]
        st.code("\n".join(lines), language=None)
