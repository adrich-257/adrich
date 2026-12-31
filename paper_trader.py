"""
ADRI AI SPOT TRADER — HYPE ONLY — PAPER TRADING
Hyperliquid HYPE/USDC spot. Public Info API only; no live orders or wallet signing.
"""
import json, os, time, math, statistics, urllib.request
from datetime import datetime, timezone

API_URL = "https://api.hyperliquid.xyz/info"
STATE_FILE = "paper_state.json"
INITIAL_CASH = 10.0
FEE_RATE = 0.001
SLIPPAGE = 0.001
TIMEFRAME = "15m"
RSI_PERIOD = 14
BUY_RSI_FIRST, BUY_RSI_SECOND = 30.0, 20.0
SELL_RSI_FIRST, SELL_RSI_SECOND = 70.0, 80.0
SPOT_BASE, SPOT_QUOTE, PERP_COIN = "HYPE", "USDC", "HYPE"

def now_ms():
    return int(time.time() * 1000)

def utc_now():
    return datetime.now(timezone.utc).isoformat()

def number(value, default=None):
    try:
        x = float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default

def api(payload):
    request = urllib.request.Request(
        API_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ADRI-HYPE-PaperTrader/1.0"},
