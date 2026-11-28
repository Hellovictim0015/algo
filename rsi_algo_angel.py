#!/usr/bin/env python3
"""
RSI 60/40 Options Buying Algo  —  Angel One SmartAPI
Client : Deepak            Built by : TechByteX

SETUP (VPS — IP must be registered as Static IP in the SmartAPI app)
    pip install smartapi-python pyotp pandas requests logzero websocket-client
    Create a file ".env" next to this script:
        ANGEL_API_KEY=xxxxxxxx
        ANGEL_CLIENT_CODE=X123456
        ANGEL_PIN=1234
        ANGEL_TOTP_SECRET=XXXXXXXXXXXXXXXX
    chmod 600 .env      # keep it private

RUN
    python3 rsi_algo_angel.py backtest 2026-08-01 2026-11-27   # purane data par test
    python3 rsi_algo_angel.py paper                            # live market, NO real orders
    python3 rsi_algo_angel.py live                             # REAL orders (client ka paisa!)

STRATEGY (confirmed by Deepak)
    RSI(14) on NIFTY / SENSEX SPOT 5-min chart. All points (15 / 20 / 5) counted on SPOT.
    Orders are placed on the option (premium): 1-step OTM CE for CALL, 1-step OTM PE for PUT.
    CALL alert : RSI crosses above 60 (prev < 60, now >= 60)  -> entry when spot breaks alert HIGH
    PUT  alert : RSI crosses below 40 (prev > 40, now <= 40)  -> entry when spot breaks alert LOW
    Stop loss  : alert-candle LOW (CALL) / HIGH (PUT), max 15 points from entry
    Trailing   : previous 5-min candle low/high; +20 -> cost; then +5 SL for every +5
    Time       : entries 09:15-15:10, square off at 15:13
"""

import csv
import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, time as dtime, date
from pathlib import Path

import pandas as pd
import requests
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HERE = Path(__file__).resolve().parent

# =========================== SETTINGS ===========================
RSI_PERIOD = 14
RSI_UPPER = 60
RSI_LOWER = 40

MAX_SL_POINTS = 15        # max initial stop loss (spot points)
BREAKEVEN_AT = 20         # profit at which SL moves to cost
TRAIL_STEP = 5            # after breakeven, SL moves 5 for every 5

CANDLE_TRAIL = True       # trail SL with previous 5-min candle low/high
CANDLE_TRAIL_AFTER = 0    # start candle trail after this much profit (0 = from entry)

ALERT_VALID_CANDLES = 0   # 0 = alert valid until new alert / day end; 1 = only next candle, ...
MAX_TRADES_PER_DAY = 0    # per index, 0 = no limit

ENTRY_START = dtime(9, 15)
ENTRY_END = dtime(15, 10)
SQUARE_OFF = dtime(15, 13)

# Per-index multiplier for all point rules (SL 15 / BE 20 / step 5). SENSEX is ~3x NIFTY,
# so e.g. 3 would mean SL 45 / BE 60 / step 15 on SENSEX. Keep 1 until Deepak confirms.
POINT_SCALE = {"NIFTY": 1, "SENSEX": 1}

# ---- backtest realism ----
# Cost per round trip in SPOT points (brokerage + taxes + slippage, converted from premium).
COST_POINTS = {"NIFTY": 2.0, "SENSEX": 5.0}
# Pessimistic = inside each 1-min bar assume price first moves AGAINST an open trade.
PESSIMISTIC_BACKTEST = True

WARMUP_DAYS = 7           # extra days of candles so RSI is warmed up
LTP_POLL_SECONDS = 1.0

INDICES = {
    # lot size is read from Angel's instrument master automatically
    "NIFTY":  {"exchange": "NSE", "token": "99926000", "opt_exchange": "NFO", "strike_step": 50,  "lots": 1},
    "SENSEX": {"exchange": "BSE", "token": "99919000", "opt_exchange": "BFO", "strike_step": 100, "lots": 1},
}
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
# ================================================================

# ---------------- editable settings (UI saves them to settings.json) ----------------
SETTINGS_FILE = HERE / "settings.json"
_TIME_KEYS = ("ENTRY_START", "ENTRY_END", "SQUARE_OFF")
_SIMPLE_KEYS = ("RSI_PERIOD", "RSI_UPPER", "RSI_LOWER", "MAX_SL_POINTS", "BREAKEVEN_AT", "TRAIL_STEP",
                "CANDLE_TRAIL", "CANDLE_TRAIL_AFTER", "ALERT_VALID_CANDLES", "MAX_TRADES_PER_DAY",
                "POINT_SCALE", "COST_POINTS", "PESSIMISTIC_BACKTEST")


def current_settings() -> dict:
    g = globals()
    d = {k: g[k] for k in _SIMPLE_KEYS}
    d.update({k: g[k].strftime("%H:%M") for k in _TIME_KEYS})
    d["LOTS"] = {n: c["lots"] for n, c in INDICES.items()}
    return json.loads(json.dumps(d))


def apply_settings(d: dict):
    g = globals()
    for k in _SIMPLE_KEYS:
        if k in d:
            g[k] = d[k]
    for k in _TIME_KEYS:
        if k in d:
            h, m = str(d[k]).split(":")
            g[k] = dtime(int(h), int(m))
    for n, lots in (d.get("LOTS") or {}).items():
        if n in INDICES:
            INDICES[n]["lots"] = int(lots)


def load_settings_file() -> bool:
    if SETTINGS_FILE.exists():
        try:
            apply_settings(json.loads(SETTINGS_FILE.read_text()))
            return True
        except Exception as ex:
            log.error(f"settings.json error: {ex}")
    return False


# ---------------- UI control files ----------------
STATUS_FILE = HERE / "status.json"       # algo -> UI: what it is doing right now
STOP_FILE = HERE / "STOP"                # UI -> algo: square off everything and exit
CONTROL_FILE = HERE / "control.json"     # UI -> algo: {"pause_entries": true/false}
PID_FILE = HERE / "algo.pid"


def entries_paused() -> bool:
    try:
        return bool(json.loads(CONTROL_FILE.read_text()).get("pause_entries"))
    except Exception:
        return False


def save_settings_file(d: dict):
    apply_settings(d)
    SETTINGS_FILE.write_text(json.dumps(current_settings(), indent=2))

log = logging.getLogger("rsi_algo")


# --------------------------- indicators ---------------------------
def rsi_wilder(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def to_5min(df1: pd.DataFrame) -> pd.DataFrame:
    df5 = df1.resample("5min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    return df5


# --------------------------- strategy core ---------------------------
@dataclass
class Alert:
    side: str          # "CALL" / "PUT"
    high: float
    low: float
    ts: object
    age: int = 0


@dataclass
class Position:
    side: str
    entry: float
    sl: float
    entry_ts: object
    max_profit: float = 0.0
    meta: dict = field(default_factory=dict)


class RSIStrategy:
    """Pure trading logic, shared by backtest and live."""

    def __init__(self, name: str):
        self.name = name
        self.refresh_params()
        self.alert = None
        self.pos = None
        self.day = None
        self.trades_today = 0
        self.trades = []

    def refresh_params(self):
        k = POINT_SCALE.get(self.name, 1)
        self.max_sl, self.be_at, self.step = MAX_SL_POINTS * k, BREAKEVEN_AT * k, TRAIL_STEP * k

    # ---- day handling
    def start_day(self, d: date):
        if d != self.day:
            self.day = d
            self.alert = None
            self.trades_today = 0

    # ---- called once when a 5-min candle closes
    def on_candle_close(self, ts, o, h, l, c, rsi, prev_rsi):
        # 1) candle trail
        p = self.pos
        if p and CANDLE_TRAIL and p.max_profit >= CANDLE_TRAIL_AFTER * POINT_SCALE.get(self.name, 1) and ts + timedelta(minutes=5) > p.entry_ts:
            self._tighten(l if p.side == "CALL" else h)

        # 2) alert ageing
        if self.alert:
            self.alert.age += 1
            if ALERT_VALID_CANDLES and self.alert.age >= ALERT_VALID_CANDLES:
                self.alert = None

        # 3) new alert
        if rsi is None or prev_rsi is None or math.isnan(rsi) or math.isnan(prev_rsi):
            return
        if prev_rsi < RSI_UPPER <= rsi:
            self.alert = Alert("CALL", h, l, ts)
            log.info(f"[{self.name}] CALL alert {ts:%d-%b %H:%M} RSI {prev_rsi:.1f}->{rsi:.1f}  H={h} L={l}")
        elif prev_rsi > RSI_LOWER >= rsi:
            self.alert = Alert("PUT", h, l, ts)
            log.info(f"[{self.name}] PUT  alert {ts:%d-%b %H:%M} RSI {prev_rsi:.1f}->{rsi:.1f}  H={h} L={l}")

    # ---- entry
    def can_enter(self, now) -> bool:
        if self.pos or not self.alert:
            return False
        if not (ENTRY_START <= now.time() < ENTRY_END):
            return False
        if MAX_TRADES_PER_DAY and self.trades_today >= MAX_TRADES_PER_DAY:
            return False
        return True

    def entry_trigger(self, price):
        """Returns trigger level if price broke the alert candle, else None."""
        a = self.alert
        if a.side == "CALL" and price > a.high:
            return a.high
        if a.side == "PUT" and price < a.low:
            return a.low
        return None

    def open(self, price, ts, meta=None):
        a = self.alert
        if a.side == "CALL":
            sl = max(a.low, price - self.max_sl)
        else:
            sl = min(a.high, price + self.max_sl)
        self.pos = Position(a.side, price, sl, ts, meta=meta or {})
        self.alert = None
        self.trades_today += 1
        log.info(f"[{self.name}] ENTRY {self.pos.side} @ {price:.2f}  SL {sl:.2f}  {ts:%d-%b %H:%M:%S} {meta or ''}")

    # ---- every price tick; returns exit reason or None
    def on_price(self, price, now):
        p = self.pos
        if not p:
            return None
        if now.time() >= SQUARE_OFF:
            return "SQUARE_OFF"
        if (p.side == "CALL" and price <= p.sl) or (p.side == "PUT" and price >= p.sl):
            locked = (p.sl - p.entry) if p.side == "CALL" else (p.entry - p.sl)
            return "SL" if locked < 0 else "TRAIL_SL"
        profit = price - p.entry if p.side == "CALL" else p.entry - price
        if profit > p.max_profit:
            p.max_profit = profit
            if p.max_profit >= self.be_at:
                lock = math.floor((p.max_profit - self.be_at) / self.step) * self.step
                self._tighten(p.entry + lock if p.side == "CALL" else p.entry - lock)
        return None

    def _tighten(self, new_sl):
        p = self.pos
        old = p.sl
        p.sl = max(p.sl, new_sl) if p.side == "CALL" else min(p.sl, new_sl)
        if p.sl != old:
            log.debug(f"[{self.name}] SL {old:.2f} -> {p.sl:.2f}")

    def close(self, price, ts, reason, extra=None):
        p = self.pos
        pts = price - p.entry if p.side == "CALL" else p.entry - price
        t = {
            "index": self.name, "side": p.side,
            "entry_time": p.entry_ts, "entry": round(p.entry, 2),
            "exit_time": ts, "exit": round(price, 2),
            "points": round(pts, 2), "max_profit": round(p.max_profit, 2),
            "reason": reason, **(p.meta or {}), **(extra or {}),
        }
        self.trades.append(t)
        self.pos = None
        log.info(f"[{self.name}] EXIT {t['side']} @ {price:.2f}  {pts:+.2f} pts  ({reason})  {ts:%d-%b %H:%M:%S}")
        return t


# --------------------------- Angel One helpers ---------------------------
def load_env():
    env = {}
    f = HERE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET"):
        env[k] = os.environ.get(k) or env.get(k)
        if not env[k]:
            raise SystemExit(f"{k} missing — put it in {f}")
    return env


def angel_login():
    import pyotp
    from SmartApi import SmartConnect
    env = load_env()
    api = SmartConnect(api_key=env["ANGEL_API_KEY"])
    for attempt in range(3):
        r = api.generateSession(env["ANGEL_CLIENT_CODE"], env["ANGEL_PIN"],
                                pyotp.TOTP(env["ANGEL_TOTP_SECRET"]).now())
        if r and r.get("status"):
            log.info(f"Angel login OK ({env['ANGEL_CLIENT_CODE']})")
            return api
        log.error(f"Angel login failed ({attempt + 1}/3): {r}")
        time.sleep(31)          # wait for next TOTP
    raise SystemExit("Angel login failed")


def candles(api, exchange, token, interval, start: datetime, end: datetime) -> pd.DataFrame:
    """interval: ONE_MINUTE (max 30 days/request) or FIVE_MINUTE (max 100 days/request)."""
    step = timedelta(days=29 if interval == "ONE_MINUTE" else 90)
    parts, cur = [], start
    while cur < end:
        stop = min(cur + step, end)
        params = {"exchange": exchange, "symboltoken": token, "interval": interval,
                  "fromdate": cur.strftime("%Y-%m-%d %H:%M"), "todate": stop.strftime("%Y-%m-%d %H:%M")}
        r = None
        for attempt in range(3):
            try:
                r = api.getCandleData(params)
                if r and r.get("status"):
                    break
            except Exception as ex:
                r = {"error": str(ex)}
            time.sleep(1.5)
        rows = (r or {}).get("data") or []
        if not rows:
            log.warning(f"no candles {exchange}:{token} {params['fromdate']} -> {params['todate']}: {(r or {}).get('message', r)}")
        else:
            df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
            df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("ts"), utc=True)).tz_convert(IST)
            parts.append(df[["open", "high", "low", "close"]].astype(float))
        cur = stop
        time.sleep(0.4)
    if not parts:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    df = pd.concat(parts)
    df = df[~df.index.duplicated()].sort_index()
    t = df.index.time
    return df[(t >= dtime(9, 15)) & (t < dtime(15, 30))]


def load_option_master() -> pd.DataFrame:
    """Angel instrument master (cached per day)."""
    cache = HERE / f"scrip_master_{date.today()}.json"
    if not cache.exists():
        log.info("Downloading Angel instrument master ...")
        cache.write_text(requests.get(SCRIP_MASTER_URL, timeout=60).text)
        for old in HERE.glob("scrip_master_*.json"):
            if old != cache:
                old.unlink(missing_ok=True)
    df = pd.DataFrame(json.loads(cache.read_text()))
    df = df[df.instrumenttype == "OPTIDX"].copy()
    df["strike_f"] = df.strike.astype(float) / 100
    df["expiry_d"] = pd.to_datetime(df.expiry, format="%d%b%Y").dt.date
    df["opt_type"] = df.symbol.str[-2:]
    return df


# --------------------------- BACKTEST ---------------------------
def simulate(name: str, df1: pd.DataFrame, test_start: date) -> list:
    """Replays 1-min bars as ticks (O-L-H-C or O-H-L-C), signals on 5-min candles."""
    df5 = to_5min(df1)
    df5["rsi"] = rsi_wilder(df5["close"])
    groups = df1.groupby(df1.index.floor("5min"))
    s = RSIStrategy(name)
    prev_rsi, last_px, last_ts = float("nan"), None, None

    for ts5, c in df5.iterrows():
        d = ts5.date()
        if d < test_start:                 # warm-up only
            prev_rsi = c.rsi
            continue
        if s.day and d != s.day and s.pos:  # data gap safety
            s.close(last_px, last_ts, "DAY_END")
        s.start_day(d)

        for bts, b in groups.get_group(ts5).iterrows():
            if PESSIMISTIC_BACKTEST and s.pos:
                path = [b.open, b.low, b.high, b.close] if s.pos.side == "CALL" else [b.open, b.high, b.low, b.close]
            else:
                path = [b.open, b.low, b.high, b.close] if b.close >= b.open else [b.open, b.high, b.low, b.close]
            entered_here = False
            k = 0
            while k < len(path):
                px = path[k]
                first = k == 0
                if s.pos:
                    reason = s.on_price(px, bts)
                    if reason:
                        fill = px if (first or reason == "SQUARE_OFF") else s.pos.sl
                        s.close(fill, bts, reason)
                if not s.pos and s.can_enter(bts):
                    lvl = s.entry_trigger(px)
                    if lvl is not None:
                        s.open(px if first else lvl, bts)
                        if PESSIMISTIC_BACKTEST and not entered_here:
                            # after a mid-bar entry, assume the bar's adverse extreme can still come
                            adverse = b.low if s.pos.side == "CALL" else b.high
                            path = path[:k + 1] + [adverse] + path[k + 1:]
                            entered_here = True
                        else:
                            s.on_price(px, bts)
                last_px, last_ts = px, bts
                k += 1

        s.on_candle_close(ts5, c.open, c.high, c.low, c.close, c.rsi, prev_rsi)
        prev_rsi = c.rsi

    if s.pos:
        s.close(last_px, last_ts, "DATA_END")
    return s.trades


def with_costs(trades: list) -> pd.DataFrame:
    df = pd.DataFrame(trades)
    if df.empty:
        return df
    df["gross"] = df.points
    df["points"] = (df.points - df["index"].map(lambda n: COST_POINTS.get(n, 0))).round(2)
    return df


def stats(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"trades": 0}
    wins, losses = df[df.points > 0], df[df.points <= 0]
    eq = df.points.cumsum()
    days = df.groupby(pd.to_datetime(df.entry_time).dt.date).points.sum()
    return {"trades": len(df), "calls": int((df.side == "CALL").sum()), "puts": int((df.side == "PUT").sum()),
            "win_rate": round(len(wins) / len(df) * 100, 1), "net_points": round(df.points.sum(), 1),
            "gross_points": round(df.gross.sum(), 1), "avg_win": round(wins.points.mean(), 1) if len(wins) else 0,
            "avg_loss": round(losses.points.mean(), 1) if len(losses) else 0,
            "best": round(df.points.max(), 1), "worst": round(df.points.min(), 1),
            "max_drawdown": round((eq - eq.cummax()).min(), 1),
            "days": len(days), "green_days": int((days > 0).sum()), "red_days": int((days <= 0).sum())}


def summarize(trades: list, title: str):
    print(f"\n========== {title} ==========")
    if not trades:
        print("No trades.")
        return
    df = with_costs(trades)
    cost = COST_POINTS.get(df["index"].iloc[0], 0)
    print(f"(costs: {cost} spot pts per trade deducted; gross total {df.gross.sum():+.1f}; "
          f"{'pessimistic' if PESSIMISTIC_BACKTEST else 'optimistic'} intrabar)")
    wins, losses = df[df.points > 0], df[df.points <= 0]
    equity = df.points.cumsum()
    dd = (equity - equity.cummax()).min()
    print(f"Trades        : {len(df)}   (CALL {sum(df.side=='CALL')} / PUT {sum(df.side=='PUT')})")
    print(f"Win rate      : {len(wins) / len(df) * 100:.1f}%")
    print(f"Total points  : {df.points.sum():+.1f}")
    print(f"Avg win/loss  : {wins.points.mean() if len(wins) else 0:+.1f} / {losses.points.mean() if len(losses) else 0:+.1f}")
    print(f"Best / worst  : {df.points.max():+.1f} / {df.points.min():+.1f}")
    print(f"Max drawdown  : {dd:.1f} pts")
    print("Exit reasons  : " + ", ".join(f"{k} {v}" for k, v in df.reason.value_counts().items()))
    days = df.groupby(pd.to_datetime(df.entry_time).dt.date).points.sum()
    print(f"Days traded   : {len(days)}  (green {sum(days > 0)} / red {sum(days <= 0)})")


def get_1min(name: str, s: date, e: date, api=None):
    """1-min spot data, cached in ./data so repeat backtests are instant. Returns (df, api)."""
    cache = HERE / "data" / f"{name}_{s}_{e}.csv"
    if cache.exists():
        df = pd.read_csv(cache, index_col=0)
        df.index = pd.DatetimeIndex(pd.to_datetime(df.index, utc=True)).tz_convert(IST)
        return df, api
    api = api or angel_login()
    cfg = INDICES[name]
    log.info(f"Fetching {name} 1-min data {s} -> {e} ...")
    df = candles(api, cfg["exchange"], cfg["token"], "ONE_MINUTE",
                 datetime.combine(s - timedelta(days=WARMUP_DAYS), dtime(9, 15)),
                 datetime.combine(e, dtime(15, 30)))
    if not df.empty and e < date.today():
        cache.parent.mkdir(exist_ok=True)
        df.to_csv(cache)
    return df, api


def run_backtest(start: str, end: str):
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    all_trades, api = [], None
    for name, cfg in INDICES.items():
        df1, api = get_1min(name, s, e, api)
        if df1.empty:
            log.error(f"No data for {name}")
            continue
        trades = simulate(name, df1, s)
        summarize(trades, f"{name}  {s} to {e}")
        all_trades += trades
    if all_trades:
        out = HERE / f"backtest_trades_{s}_{e}.csv"
        pd.DataFrame(all_trades).to_csv(out, index=False)
        print(f"\nAll trades saved to {out}")
        print("Note: points are SPOT points. Option P&L is roughly spot points x delta (~0.4-0.5 for 1-step OTM).")


# --------------------------- LIVE / PAPER ---------------------------
class LiveTrader:
    def __init__(self, api, real_orders: bool):
        self.api = api
        self.real = real_orders
        self.master = load_option_master()
        self.strats = {n: RSIStrategy(n) for n in INDICES}
        self.last_candle = {n: None for n in INDICES}
        self.last_fetch = {n: 0.0 for n in INDICES}
        self.entry_cooldown = {n: 0.0 for n in INDICES}
        today = datetime.now(IST).date()
        for s in self.strats.values():
            s.start_day(today)
        self.trades_file = HERE / f"trades_{today}.csv"

    # ---- market data
    def ltps(self, exch_tokens: dict) -> dict:
        """{'NSE': ['99926000'], ...} -> {('NSE','99926000'): ltp}"""
        try:
            r = self.api.getMarketData("LTP", exch_tokens)
        except Exception as ex:
            log.warning(f"LTP error: {ex}")
            return {}
        out = {}
        for q in ((r or {}).get("data") or {}).get("fetched", []):
            out[(q.get("exchange"), str(q.get("symbolToken")))] = float(q.get("ltp"))
        return out

    def index_ltps(self) -> dict:
        req = {}
        for cfg in INDICES.values():
            req.setdefault(cfg["exchange"], []).append(cfg["token"])
        got = self.ltps(req)
        return {n: got[(c["exchange"], c["token"])] for n, c in INDICES.items() if (c["exchange"], c["token"]) in got}

    def update_candles(self, name, now):
        """Fetch 5-min candles shortly after each candle closes and feed closed ones to strategy."""
        cfg = INDICES[name]
        bucket = now.replace(second=0, microsecond=0, minute=now.minute - now.minute % 5)
        expected_last = bucket - timedelta(minutes=5)
        if self.last_candle[name] is not None and self.last_candle[name] >= expected_last:
            return
        if now < bucket + timedelta(seconds=3) or time.time() - self.last_fetch[name] < 4:
            return
        self.last_fetch[name] = time.time()
        today = now.date()
        df = candles(self.api, cfg["exchange"], cfg["token"], "FIVE_MINUTE",
                     datetime.combine(today - timedelta(days=WARMUP_DAYS), dtime(9, 15)),
                     now.replace(tzinfo=None))
        if df.empty:
            return
        df = df[df.index + timedelta(minutes=5) <= now]       # closed candles only
        df["rsi"] = rsi_wilder(df["close"])
        if self.last_candle[name] is None:                     # first run: start fresh from now
            self.last_candle[name] = df.index[-1]
            log.info(f"[{name}] ready. last candle {df.index[-1]:%d-%b %H:%M} RSI {df.rsi.iloc[-1]:.1f}")
            return
        rsi_prev = df["rsi"].shift(1)
        for ts, c in df[df.index > self.last_candle[name]].iterrows():
            if ts.date() == today:
                self.strats[name].on_candle_close(ts, c.open, c.high, c.low, c.close, c.rsi, rsi_prev.loc[ts])
            self.last_candle[name] = ts

    # ---- options
    def pick_option(self, name, side, spot):
        cfg = INDICES[name]
        step = cfg["strike_step"]
        atm = round(spot / step) * step
        strike = atm + step if side == "CALL" else atm - step       # one step OTM
        typ = "CE" if side == "CALL" else "PE"
        today = datetime.now(IST).date()
        m = self.master
        m = m[(m.name == name) & (m.exch_seg == cfg["opt_exchange"]) & (m.expiry_d >= today)]
        if m.empty:
            log.error(f"[{name}] no options in instrument master")
            return None
        expiry = m.expiry_d.min()
        row = m[(m.expiry_d == expiry) & (abs(m.strike_f - strike) < 0.01) & (m.opt_type == typ)]
        if row.empty:
            log.error(f"[{name}] {strike}{typ} {expiry} not found")
            return None
        r = row.iloc[0]
        opt = {"strike": strike, "type": typ, "expiry": str(expiry), "symbol": r.symbol,
               "token": str(r.token), "lot_size": int(float(r.lotsize))}
        p = self.ltps({cfg["opt_exchange"]: [opt["token"]]})
        opt["entry_premium"] = p.get((cfg["opt_exchange"], opt["token"]))
        return opt

    def place(self, name, opt, txn) -> bool:
        cfg = INDICES[name]
        qty = cfg["lots"] * opt["lot_size"]
        if not self.real:
            log.info(f"[{name}] PAPER {txn} {qty} x {opt['symbol']}")
            return True
        params = {"variety": "NORMAL", "tradingsymbol": opt["symbol"], "symboltoken": opt["token"],
                  "transactiontype": txn, "exchange": cfg["opt_exchange"], "ordertype": "MARKET",
                  "producttype": "INTRADAY", "duration": "DAY", "quantity": str(qty)}
        for attempt in range(3):
            try:
                oid = self.api.placeOrder(dict(params))
                if oid:
                    log.info(f"[{name}] ORDER {txn} {qty} x {opt['symbol']} -> order id {oid}")
                    return True
                log.error(f"[{name}] order rejected ({attempt + 1}/3)")
            except Exception as ex:
                log.error(f"[{name}] order error ({attempt + 1}/3): {ex}")
            time.sleep(1)
        return False

    # ---- trading actions
    def try_enter(self, name, spot, now):
        s = self.strats[name]
        if not s.can_enter(now) or s.entry_trigger(spot) is None:
            return
        if time.time() < self.entry_cooldown[name]:
            return
        self.entry_cooldown[name] = time.time() + 5
        opt = self.pick_option(name, s.alert.side, spot)
        if not opt or not self.place(name, opt, "BUY"):
            return
        s.open(spot, now, meta=opt)

    def exit(self, name, spot, now, reason):
        s = self.strats[name]
        opt = s.pos.meta
        if not self.place(name, opt, "SELL"):
            log.critical(f"[{name}] EXIT ORDER FAILED — SQUARE OFF MANUALLY IN ANGEL ONE NOW!")
            return
        p = self.ltps({INDICES[name]["opt_exchange"]: [opt["token"]]})
        t = s.close(spot, now, reason, extra={"exit_premium": p.get((INDICES[name]["opt_exchange"], opt["token"]))})
        self.save_trade(t)

    def save_trade(self, t):
        new = not self.trades_file.exists()
        with open(self.trades_file, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(t.keys()))
            if new:
                w.writeheader()
            w.writerow(t)

    # ---- UI control / status
    def write_status(self, state, spots=None, force=False):
        if not force and time.time() - getattr(self, "_last_status", 0) < 2:
            return
        self._last_status = time.time()
        st = {"pid": os.getpid(), "mode": "LIVE" if self.real else "PAPER", "state": state,
              "updated": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), "paused": entries_paused(),
              "indices": {}}
        for n, s in self.strats.items():
            p = s.pos
            st["indices"][n] = {
                "spot": (spots or {}).get(n),
                "trades_today": s.trades_today,
                "alert": None if not s.alert else {"side": s.alert.side, "high": s.alert.high, "low": s.alert.low,
                                                   "at": f"{s.alert.ts:%H:%M}"},
                "position": None if not p else {"side": p.side, "entry": round(p.entry, 2), "sl": round(p.sl, 2),
                                                "max_profit": round(p.max_profit, 2),
                                                "option": p.meta.get("symbol"), "since": f"{p.entry_ts:%H:%M:%S}"},
            }
        try:
            tmp = STATUS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, default=str))
            tmp.replace(STATUS_FILE)
        except Exception:
            pass

    def square_off_all(self, reason):
        spots = self.index_ltps()
        for n, s in self.strats.items():
            if s.pos:
                spot = spots.get(n) or s.pos.entry
                self.exit(n, spot, datetime.now(IST), reason)

    # ---- main loop
    def run(self):
        log.info(f"Started in {'LIVE (REAL ORDERS)' if self.real else 'PAPER'} mode (pid {os.getpid()})")
        STOP_FILE.unlink(missing_ok=True)
        mtime = SETTINGS_FILE.stat().st_mtime if SETTINGS_FILE.exists() else 0
        spots = {}
        try:
            while True:
                now = datetime.now(IST)
                if STOP_FILE.exists():                       # STOP pressed in the UI
                    log.warning("STOP requested from UI — squaring off and exiting")
                    self.square_off_all("MANUAL_STOP")
                    STOP_FILE.unlink(missing_ok=True)
                    break
                m = SETTINGS_FILE.stat().st_mtime if SETTINGS_FILE.exists() else 0
                if m != mtime:                       # settings changed from the UI -> apply live
                    mtime = m
                    if load_settings_file():
                        for s in self.strats.values():
                            s.refresh_params()
                        log.info(f"Settings reloaded: {current_settings()}")
                if now.weekday() >= 5:
                    log.info("Weekend — nothing to do.")
                    break
                if now.time() < dtime(9, 15):
                    self.write_status("waiting for 09:15")
                    time.sleep(2)
                    continue
                if now.time() >= dtime(15, 16) and not any(s.pos for s in self.strats.values()):
                    break
                for name in INDICES:
                    try:
                        self.update_candles(name, now)
                    except Exception as ex:
                        log.warning(f"[{name}] candle update error: {ex}")
                spots = self.index_ltps() or spots
                for name, spot in spots.items():
                    s = self.strats[name]
                    try:
                        if s.pos:
                            reason = s.on_price(spot, now)
                            if reason:
                                self.exit(name, spot, now, reason)
                        elif not entries_paused():
                            self.try_enter(name, spot, now)
                    except Exception as ex:
                        log.error(f"[{name}] trade loop error: {ex}")
                self.write_status("running", spots)
                time.sleep(LTP_POLL_SECONDS)
        finally:
            self.write_status("stopped", spots, force=True)
            PID_FILE.unlink(missing_ok=True)
        summarize(sum((s.trades for s in self.strats.values()), []), f"Today {datetime.now(IST).date()}")


# --------------------------- main ---------------------------
def setup_logging():
    fmt = "%(asctime)s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=fmt, handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(HERE / f"algo_{datetime.now(IST):%Y%m%d}.log"),
    ])


load_settings_file()

if __name__ == "__main__":
    setup_logging()
    mode = sys.argv[1] if len(sys.argv) > 1 else "paper"
    if mode == "backtest":
        if len(sys.argv) < 4:
            raise SystemExit("Usage: python3 rsi_algo_angel.py backtest YYYY-MM-DD YYYY-MM-DD")
        run_backtest(sys.argv[2], sys.argv[3])
    elif mode in ("paper", "live"):
        PID_FILE.write_text(str(os.getpid()))
        LiveTrader(angel_login(), real_orders=(mode == "live")).run()
    else:
        raise SystemExit("Mode must be: backtest | paper | live")
