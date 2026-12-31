
"""
ADRI AI SPOT TRADER
HYPE/USDC ONLY — PAPER TRADING
Public Hyperliquid Info API only.
No live orders, no wallet signing.
"""

import json
import os
import time
import math
import statistics
import urllib.request
from datetime import datetime, timezone

# =========================
# CONFIGURATION
# =========================

API_URL = "https://api.hyperliquid.xyz/info"
STATE_FILE = "paper_state.json"

INITIAL_CASH = 10.0
FEE_RATE = 0.001
SLIPPAGE = 0.001

TIMEFRAME = "15m"
RSI_PERIOD = 14

BUY_RSI_FIRST = 30.0
BUY_RSI_SECOND = 20.0

SELL_RSI_FIRST = 70.0
SELL_RSI_SECOND = 80.0

SPOT_BASE = "HYPE"
SPOT_QUOTE = "USDC"
PERP_COIN = "HYPE"

# =========================
# GENERAL FUNCTIONS
# =========================

def now_ms():
    return int(time.time() * 1000)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def number(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def api(payload):
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "ADRI-HYPE-PaperTrader/1.0"
        },
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


# =========================
# STATE MANAGEMENT
# =========================

def load_state():

    if not os.path.exists(STATE_FILE):
        return {
            "cash": INITIAL_CASH,
            "position": None,
            "trades": [],
            "oi_history": {},
            "funding_cache": {},
            "scan_count": 0
        }

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)

    if not isinstance(state, dict):
        raise ValueError("Invalid state file. State preserved.")

    cash = number(state.get("cash"))

    if cash is None or cash < 0:
        raise ValueError("Invalid cash balance. State preserved.")

    if not isinstance(state.get("trades", []), list):
        raise ValueError("Invalid trade history. State preserved.")

    defaults = {
        "position": None,
        "trades": [],
        "oi_history": {},
        "funding_cache": {},
        "scan_count": 0
    }

    for key, value in defaults.items():
        state.setdefault(key, value)

    return state


def save_state(state):

    temporary_file = STATE_FILE + ".tmp"

    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())

    os.replace(temporary_file, STATE_FILE)


# =========================
# RSI
# =========================

def calculate_rsi(closes, period=RSI_PERIOD):

    if len(closes) < period + 1:
        raise ValueError("Not enough completed candles for RSI.")

    changes = [
        closes[i] - closes[i - 1]
        for i in range(len(closes) - period, len(closes))
    ]

    gains = sum(max(change, 0) for change in changes) / period
    losses = sum(max(-change, 0) for change in changes) / period

    if losses == 0:
        return 100.0 if gains else 50.0

    relative_strength = gains / losses

    return 100.0 - (100.0 / (1.0 + relative_strength))


# =========================
# HYPERLIQUID SPOT MARKET
# =========================

def get_hype_spot():

    result = api({
        "type": "spotMetaAndAssetCtxs"
    })

    if not isinstance(result, list) or len(result) != 2:
        raise RuntimeError("Invalid Hyperliquid spot response.")

    metadata, contexts = result

    tokens = {
        int(token["index"]): token.get("name")
        for token in metadata.get("tokens", [])
        if "index" in token
    }

    for index, market in enumerate(metadata.get("universe", [])):

        token_ids = market.get("tokens", [])

        if len(token_ids) != 2:
            continue

        base = tokens.get(int(token_ids[0]))
        quote = tokens.get(int(token_ids[1]))

        if base != SPOT_BASE or quote != SPOT_QUOTE:
            continue

        if index >= len(contexts):
            raise RuntimeError("HYPE spot context unavailable.")

        context = contexts[index]

        price = (
            number(context.get("midPx"))
            or number(context.get("markPx"))
        )

        if price is None or price <= 0:
            raise RuntimeError("Invalid HYPE spot price.")

        coin = market.get("name")

        if not coin:
            coin = "@" + str(market.get("index", index))

        return {
            "name": "HYPE/USDC",
            "coin": str(coin),
            "price": price,
            "volume_24h": number(
                context.get("dayNtlVlm"), 0.0
            )
        }

    raise RuntimeError("HYPE/USDC spot market not found.")


# =========================
# HYPE PERPETUAL OI/FUNDING
# =========================

def get_hype_perp():

    result = api({
        "type": "metaAndAssetCtxs"
    })

    if not isinstance(result, list) or len(result) != 2:
        raise RuntimeError("Invalid HYPE perpetual response.")

    metadata, contexts = result

    for market, context in zip(
        metadata.get("universe", []),
        contexts
    ):

        if market.get("name") == PERP_COIN:

            oi = number(context.get("openInterest"))
            funding = number(context.get("funding"))

            if oi is None or funding is None:
                raise RuntimeError("HYPE OI/Funding unavailable.")

            return {
                "oi": oi,
                "funding": funding
            }

    raise RuntimeError("HYPE perpetual market not found.")


# =========================
# CANDLE DATA
# =========================

def get_candles(coin):

    end_time = now_ms()

    result = api({
        "type": "candleSnapshot",
        "req": {
            "coin": coin,
            "interval": TIMEFRAME,
            "startTime": end_time - 220 * 15 * 60 * 1000,
            "endTime": end_time
        }
    })

    if not isinstance(result, list):
        raise RuntimeError("HYPE candle data unavailable.")

    completed = []

    for candle in result:

        close_time = number(candle.get("T"))

        if close_time is not None and close_time < end_time:
            completed.append(candle)

    completed.sort(key=lambda candle: int(candle["t"]))

    if len(completed) < RSI_PERIOD + 2:
        raise RuntimeError("Not enough completed 15m candles.")

    return completed


# =========================
# ENGULFING DETECTION
# =========================

def detect_engulfing(data):

    previous = data[-2]
    current = data[-1]

    previous_open = float(previous["o"])
    previous_close = float(previous["c"])

    current_open = float(current["o"])
    current_close = float(current["c"])

    bullish = (
        previous_close < previous_open
        and current_close > current_open
        and current_open <= previous_close
        and current_close >= previous_open
    )

    bearish = (
        previous_close > previous_open
        and current_close < current_open
        and current_open >= previous_close
        and current_close <= previous_open
    )

    return bullish, bearish, int(current["t"])


# =========================
# OPEN INTEREST HISTORY
# =========================

def update_oi_history(state, current_oi):

    history = state["oi_history"].setdefault(
        PERP_COIN, []
    )

    current_time = now_ms()

    if (
        not history
        or current_time - int(history[-1]["time"]) >= 60000
    ):
        history.append({
            "time": current_time,
            "oi": current_oi
        })

    cutoff = current_time - 72 * 3600 * 1000

    state["oi_history"][PERP_COIN] = [
        item for item in history
        if int(item["time"]) >= cutoff
    ][-500:]


def calculate_oi_change(state, minutes):

    history = state["oi_history"].get(PERP_COIN, [])

    if len(history) < 2:
        return None

    target_time = now_ms() - minutes * 60000

    tolerance = 20 if minutes == 60 else 45

    candidates = [
        item for item in history
        if abs(int(item["time"]) - target_time)
        <= tolerance * 60000
    ]

    if not candidates:
        return None

    previous = min(
        candidates,
        key=lambda item: abs(
            int(item["time"]) - target_time
        )
    )

    old_oi = float(previous["oi"])
    current_oi = float(history[-1]["oi"])

    if old_oi <= 0:
        return None

    return (current_oi / old_oi - 1) * 100


# =========================
# FUNDING RATE FILTER
# =========================

def funding_filter(state, current_rate):

    cache = state["funding_cache"].get(PERP_COIN, {})

    if now_ms() - int(cache.get("fetched_at", 0)) > 6 * 3600 * 1000:

        history = api({
            "type": "fundingHistory",
            "coin": PERP_COIN,
            "startTime": now_ms() - 7 * 24 * 3600 * 1000,
            "endTime": now_ms()
        })

        rates = [
            number(item.get("fundingRate"))
            for item in history
            if number(item.get("fundingRate")) is not None
        ]

        cache = {
            "fetched_at": now_ms(),
            "rates": rates[-200:]
        }

        state["funding_cache"][PERP_COIN] = cache

    rates = cache.get("rates", [])

    if len(rates) < 12:
        return True, "WARMUP", None

    ordered = sorted(rates)

    percentile_90 = ordered[
        int(0.90 * (len(ordered) - 1))
    ]

    median = statistics.median(rates)

    mad = statistics.median([
        abs(rate - median)
        for rate in rates
    ]) or 1e-12

    limit = max(
        percentile_90,
        median + 3 * mad
    )

    allowed = current_rate <= limit

    status = (
        "OK"
        if allowed
        else "EXTREME_POSITIVE_FUNDING"
    )

    return allowed, status, limit


# =========================
# TRADE RECORD
# =========================

def record_trade(
    state,
    action,
    price,
    quantity,
    pnl,
    reason,
    stage
):

    state["trades"].append({
        "time": utc_now(),
        "coin": "HYPE/USDC",
        "action": action,
        "price": round(price, 10),
        "quantity": round(quantity, 10),
        "pnl": round(pnl, 8),
        "reason": reason,
        "stage": stage
    })


# =========================
# BUY
# =========================

def buy_hype(state, market, stage, reason):

    budget = float(state["cash"]) * 0.5

    if budget <= 0:
        return False

    execution_price = market["price"] * (1 + SLIPPAGE)

    quantity = (
        budget * (1 - FEE_RATE) / execution_price
    )

    state["cash"] = float(state["cash"]) - budget

    position = state.get("position")

    if position is None:

        state["position"] = {
            "coin": market["coin"],
            "market_name": "HYPE/USDC",
            "entry_price": execution_price,
            "quantity": quantity,
            "cost": budget,
            "mark_price": market["price"],
            "entry_time": utc_now(),
            "entry_stage": 1,
            "exit_stage": 0,
            "last_exit_candle_time": None,
            "strategy": "ADRI RSI Staged HYPE"
        }

    else:

        position["quantity"] = (
            float(position["quantity"]) + quantity
        )

        position["cost"] = (
            float(position["cost"]) + budget
        )

        position["entry_price"] = (
            position["cost"] / position["quantity"]
        )

        position["entry_stage"] = 2
        position["mark_price"] = market["price"]

    record_trade(
        state,
        "BUY",
        execution_price,
        quantity,
        0,
        reason,
        stage
    )

    return True


# =========================
# SELL
# =========================

def sell_hype(
    state,
    market,
    fraction,
    reason,
    stage
):

    position = state.get("position")

    if not position:
        return False

    old_quantity = float(position["quantity"])
    old_cost = float(position["cost"])

    quantity = old_quantity * fraction

    execution_price = market["price"] * (1 - SLIPPAGE)

    proceeds = (
        quantity
        * execution_price
        * (1 - FEE_RATE)
    )

    allocated_cost = (
        old_cost * quantity / old_quantity
    )

    pnl = proceeds - allocated_cost

    state["cash"] = (
        float(state["cash"]) + proceeds
    )

    record_trade(
        state,
        "SELL",
        execution_price,
        quantity,
        pnl,
        reason,
        stage
    )

    remaining = old_quantity - quantity

    if remaining <= 1e-12:
        state["position"] = None

    else:

        position["quantity"] = remaining
        position["cost"] = old_cost - allocated_cost
        position["mark_price"] = market["price"]
        position["exit_stage"] = stage

    return True


# =========================
# STRATEGY
# =========================

def run_strategy(state, market, perp):

    data = get_candles(market["coin"])

    closes = [
        float(candle["c"])
        for candle in data
    ]

    current_rsi = calculate_rsi(closes)

    bullish, bearish, candle_time = detect_engulfing(data)

    oi_1h = calculate_oi_change(state, 60)
    oi_4h = calculate_oi_change(state, 240)

    funding_ok, funding_status, funding_limit = (
        funding_filter(state, perp["funding"])
    )

    # OI is a buy-side confirmation when available.
    # Missing history is treated as warm-up, not as a negative signal.
    oi_ok = (
        (oi_1h is None or oi_1h > 0)
        and (oi_4h is None or oi_4h >= 0)
    )

    snapshot = {
        "name": "HYPE/USDC",
        "coin": market["coin"],
        "price": market["price"],
        "volume_24h": market["volume_24h"],
        "rsi14": round(current_rsi, 4),
        "timeframe": TIMEFRAME,
        "bullish_engulfing": bullish,
        "bearish_engulfing": bearish,
        "last_candle_time": candle_time,
        "oi_change_1h": oi_1h,
        "oi_change_4h": oi_4h,
        "funding_rate": perp["funding"],
        "funding_rate_percent": perp["funding"] * 100,
        "funding_status": funding_status,
        "funding_limit": funding_limit,
        "signal": "WAIT",
        "updated_at": utc_now()
    }

    position = state.get("position")

    if position:

        position.setdefault("entry_stage", 1)
        position.setdefault("exit_stage", 0)
        position.setdefault("last_exit_candle_time", None)

        position["mark_price"] = market["price"]

        entry_stage = int(position["entry_stage"])
        exit_stage = int(position["exit_stage"])

        # SECOND BUY
        if (
            entry_stage == 1
            and current_rsi <= BUY_RSI_SECOND
            and bullish
            and oi_ok
            and funding_ok
        ):

            if buy_hype(
                state,
                market,
                2,
                "RSI<=20 + BULLISH_ENGULFING + OI/FUNDING"
            ):
                snapshot["signal"] = "BUY_STAGE_2"

        # FIRST SELL: SELL 50%
        elif (
            exit_stage == 0
            and current_rsi >= SELL_RSI_FIRST
            and bearish
        ):

            sell_hype(
                state,
                market,
                0.5,
                "RSI>=70 + BEARISH_ENGULFING",
                1
            )

            if state.get("position"):
                state["position"]["last_exit_candle_time"] = candle_time

            snapshot["signal"] = "SELL_STAGE_1"

        # SECOND SELL: SELL 50% OF REMAINING
        elif (
            exit_stage == 1
            and current_rsi >= SELL_RSI_SECOND
            and bearish
        ):

            sell_hype(
                state,
                market,
                0.5,
                "RSI>=80 + BEARISH_ENGULFING",
                2
            )

            if state.get("position"):
                state["position"]["last_exit_candle_time"] = candle_time

            snapshot["signal"] = "SELL_STAGE_2"

        # FINAL SELL: SELL ALL REMAINING 25%
        elif (
            exit_stage == 2
            and bearish
            and candle_time > int(
                position.get("last_exit_candle_time") or 0
            )
        ):

            sell_hype(
                state,
                market,
                1.0,
                "FINAL EXIT: NEW BEARISH ENGULFING AFTER SELL 2",
                3
            )

            snapshot["signal"] = "FINAL_EXIT_REMAINING_HYPE"

        current_position = state.get("position")

        snapshot["entry_stage"] = (
            current_position.get("entry_stage")
            if current_position else entry_stage
        )

        snapshot["exit_stage"] = (
            current_position.get("exit_stage")
            if current_position else exit_stage
        )

        return snapshot

    # FIRST BUY: USE 50% OF AVAILABLE CASH
    if (
        current_rsi <= BUY_RSI_FIRST
        and bullish
        and oi_ok
        and funding_ok
    ):

        if buy_hype(
            state,
            market,
            1,
            "RSI<=30 + BULLISH_ENGULFING + OI/FUNDING"
        ):
            snapshot["signal"] = "BUY_STAGE_1"

    return snapshot


# =========================
# MAIN
# =========================

def main():

    print(
        "ADRI AI SPOT TRADER — HYPE/USDC ONLY",
        flush=True
    )

    print(
        "PAPER MODE — LIVE TRADING DISABLED",
        flush=True
    )

    state = load_state()

    position = state.get("position")

    # Protect an existing legacy position if it is not identifiable as HYPE.
    if position and position.get("market_name") not in (
        None,
        "HYPE/USDC"
    ):

        legacy_coin = str(position.get("coin", ""))

        if legacy_coin not in (
            "HYPE",
            "HYPE/USDC",
            "@107"
        ):

            state["last_scan"] = utc_now()
            state["last_scan_status"] = (
                "BLOCKED_NON_HYPE_LEGACY_POSITION"
            )

            state["scan_errors"] = [
                "Existing non-HYPE position preserved. No trade made."
            ]

            save_state(state)

            print(
                "BLOCKED: non-HYPE legacy position preserved.",
                flush=True
            )

            return

    errors = []
    snapshots = []

    try:

        market = get_hype_spot()

        print(
            f"Spot: {market['name']} | "
            f"API coin: {market['coin']} | "
            f"Price: {market['price']}",
            flush=True
        )

        perp = get_hype_perp()

        print(
            f"HYPE Perpetual OI: {perp['oi']} | "
            f"Funding: {perp['funding']}",
            flush=True
        )

        update_oi_history(state, perp["oi"])

        snapshot = run_strategy(
            state,
            market,
            perp
        )

        snapshots.append(snapshot)

        print(
            f"RSI(14): {snapshot['rsi14']} | "
            f"Bullish Engulfing: {snapshot['bullish_engulfing']} | "
            f"Bearish Engulfing: {snapshot['bearish_engulfing']}",
            flush=True
        )

        print(
            f"OI 1h: {snapshot['oi_change_1h']}% | "
            f"OI 4h: {snapshot['oi_change_4h']}% | "
            f"Funding: {snapshot['funding_status']}",
            flush=True
        )

        print(
            f"Signal: {snapshot['signal']}",
            flush=True
        )

    except Exception as error:

        errors.append(
            f"{type(error).__name__}: {error}"
        )

        print(
            "HYPE SCAN ERROR: " + errors[-1],
            flush=True
        )

    state["markets"] = snapshots
    state["scan_errors"] = errors
    state["last_scan"] = utc_now()
    state["updated_at"] = utc_now()

    state["scan_count"] = (
        int(state.get("scan_count", 0)) + 1
    )

    state["last_scan_status"] = (
        "SUCCESS" if not errors else "ERROR"
    )

    state["strategy"] = {
        "name": "ADRI RSI Staged HYPE",
        "asset": "HYPE/USDC",
        "timeframe": TIMEFRAME,
        "rsi_period": RSI_PERIOD,
        "buy_rsi_levels": [
            BUY_RSI_FIRST,
            BUY_RSI_SECOND
        ],
        "sell_rsi_levels": [
            SELL_RSI_FIRST,
            SELL_RSI_SECOND
        ],
        "buy_allocation": (
            "50% cash, then 50% remaining cash"
        ),
        "sell_allocation": (
            "50%, then 50% remaining position"
        ),
        "final_exit": (
            "Sell remaining HYPE on a new Bearish Engulfing "
            "after SELL stage 2"
        ),
        "stop_loss": False,
        "mode": "PAPER_ONLY",
        "real_trading_enabled": False
    }

    # =========================
    # ACCOUNTING
    # =========================

    position_value = 0.0
    unrealized_pnl = 0.0

    if state.get("position"):

        position = state["position"]

        mark_price = float(
            position.get(
                "mark_price",
                position["entry_price"]
            )
        )

        quantity = float(position["quantity"])
        cost = float(position["cost"])

        position_value = quantity * mark_price

        estimated_exit_value = (
            quantity
            * mark_price
            * (1 - SLIPPAGE)
            * (1 - FEE_RATE)
        )

        unrealized_pnl = estimated_exit_value - cost

    realized_pnl = sum(
        float(trade.get("pnl", 0))
        for trade in state["trades"]
        if trade.get("action") == "SELL"
    )

    if state.get("initial_capital") is None:

        open_cost = (
            float(state["position"]["cost"])
            if state.get("position")
            else 0.0
        )

        state["initial_capital"] = round(
            float(state["cash"])
            + open_cost
            - realized_pnl,
            8
        )

    equity = (
        float(state["cash"])
        + position_value
    )

    state.update({
        "position_value": round(position_value, 8),
        "unrealized_pnl": round(unrealized_pnl, 8),
        "realized_pnl": round(realized_pnl, 8),
        "equity": round(equity, 8),
        "total_pnl": round(
            equity - float(state["initial_capital"]),
            8
        )
    })

    save_state(state)

    print(
        f"Cash: ${state['cash']:.4f} | "
        f"Position value: ${position_value:.4f} | "
        f"Equity: ${equity:.4f}",
        flush=True
    )

    print(
        f"Realized P/L: ${realized_pnl:.4f} | "
        f"Unrealized P/L: ${unrealized_pnl:.4f}",
        flush=True
    )

    print(
        f"Scan status: {state['last_scan_status']} | "
        "State saved.",
        flush=True
    )


if __name__ == "__main__":
    main()
