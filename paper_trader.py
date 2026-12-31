import json, os, time, math, urllib.request, statistics
from datetime import datetime, timezone

# ADRI AI SPOT TRADER — HYPE/USDC ONLY — PAPER TRADING ONLY
# Public Hyperliquid Info API only. No order endpoint or wallet signing.

API = "https://api.hyperliquid.xyz/info"
INITIAL_CASH = 10.0
FEE_RATE = 0.001
SLIPPAGE = 0.001
STATE_FILE = "paper_state.json"

SPOT_BASE, SPOT_QUOTE, PERP_COIN = "HYPE", "USDC", "HYPE"
TIMEFRAME, RSI_PERIOD = "15m", 14
BUY_RSI_1, BUY_RSI_2 = 30.0, 20.0
SELL_RSI_1, SELL_RSI_2 = 70.0, 80.0
OI_KEEP_MS = 72 * 3600 * 1000
FUNDING_LOOKBACK_MS = 7 * 24 * 3600 * 1000
FUNDING_REFRESH_MS = 6 * 3600 * 1000


def now_ms():
    return int(time.time() * 1000)


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def num(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default
