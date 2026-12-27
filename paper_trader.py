
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

API = "https://api.hyperliquid.xyz/info"

INITIAL_CASH = 10.0
FEE_RATE = 0.001
SLIPPAGE = 0.001
STOP_LOSS = 0.03
TAKE_PROFIT = 0.06
MAX_POSITIONS = 1
MAX_MARKETS = 5
STATE_FILE = "paper_state.json"


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def api_request(payload):
    data = json.dumps(payload).encode()
    request = urllib.request.Request(
        API,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode())


def ema(values, period):
    result = values[0]
    alpha = 2 / (period + 1)

    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result

    return result


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            state = json.load(f)
    else:
        state = {
            "cash": INITIAL_CASH,
            "position": None,
            "trades": [],
            "last_scan": None
        }

    # Preserve existing trading history and positions.
    state.setdefault("cash", INITIAL_CASH)
    state.setdefault("position", None)
    state.setdefault("trades", [])
    state.setdefault("last_scan", None)
    state.setdefault("markets", [])
    state.setdefault("scan_count", 0)
    state.setdefault("scan_errors", [])
    state.setdefault("last_scan_status", "NOT STARTED")

    return state


def save_state(state):
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w") as f:
        json.dump(state, f, indent=2)

    os.replace(temp_file, STATE_FILE)


def get_markets():
    meta, contexts = api_request({
        "type": "spotMetaAndAssetCtxs"
    })

    context_map = {
        item.get("coin"): item
        for item in contexts
        if item.get("coin")
    }

    markets = []

    for market in meta["universe"]:
        tokens = market.get("tokens", [])

        if len(tokens) != 2 or tokens[1] != 0:
            continue

        index = market["index"]
        name = market["name"]

        coin = (
            name if market.get("isCanonical")
            else f"@{index}"
        )

        ctx = context_map.get(coin)

        if not ctx:
            continue

        try:
            price = float(ctx.get("midPx") or 0)
            volume = float(ctx.get("dayNtlVlm") or 0)
        except (ValueError, TypeError):
            continue

        if price <= 0 or volume < 10000:
            continue

        markets.append({
            "name": name,
            "coin": coin,
            "volume": volume,
            "price": price
        })

    return sorted(
        markets,
        key=lambda x: x["volume"],
        reverse=True
    )


def get_candles(coin):
    now = int(time.time() * 1000)

    result = api_request({
        "type": "candleSnapshot",
        "req": {
            "coin": coin,
            "interval": "15m",
            "startTime": now - 100 * 15 * 60 * 1000,
            "endTime": now
        }
    })

    if not isinstance(result, list):
        return []

    return sorted(result, key=lambda x: x["t"])


def position_matches(position, market):
    if not position:
        return False

    identifiers = {
        str(position.get("coin", "")),
        str(position.get("market_name", ""))
    }

    return (
        market["coin"] in identifiers
        or market["name"] in identifiers
    )


def close_position(state, price, reason):
    position = state["position"]

    exit_price = price * (1 - SLIPPAGE)
    proceeds = position["quantity"] * exit_price
    fee = proceeds * FEE_RATE
    net_proceeds = proceeds - fee

    pnl = net_proceeds - position["cost"]
    state["cash"] += net_proceeds

    state["trades"].append({
        "time": now_utc(),
        "coin": position.get("market_name", position["coin"]),
        "action": "SELL",
        "price": exit_price,
        "pnl": round(pnl, 6),
        "reason": reason
    })

    print(
        f"SELL {position['coin']} | "
        f"PnL: ${pnl:.4f} | Reason: {reason}"
    )

    state["position"] = None


def process_market(state, market):
    position = state["position"]
    is_held_market = position_matches(position, market)

    # Update current market price for an open position.
    if is_held_market:
        position["mark_price"] = market["price"]
        position["last_price_update"] = now_utc()

    candles = get_candles(market["coin"])

    if len(candles) < 30:
        print(f"Insufficient candles: {market['name']}")
        return None

    # Ignore newest possibly incomplete candle.
    candles = candles[:-1]

    prices = [float(c["c"]) for c in candles]

    if not prices or any(p <= 0 for p in prices):
        return None

    fast = ema(prices, 9)
    slow = ema(prices, 21)

    previous_fast = ema(prices[:-1], 9)
    previous_slow = ema(prices[:-1], 21)

    signal = "HOLD"

    if fast > slow:
        signal = "BULLISH"
    elif fast < slow:
        signal = "BEARISH"

    bullish_cross = (
        previous_fast <= previous_slow
        and fast > slow
        and prices[-1] > slow
    )

    print(
        f"{market['name']} | "
        f"Price: {market['price']} | "
        f"EMA9: {fast:.6f} | "
        f"EMA21: {slow:.6f} | "
        f"Signal: {signal}"
    )

    snapshot = {
        "name": market["name"],
        "coin": market["coin"],
        "price": market["price"],
        "volume": market["volume"],
        "ema9": fast,
        "ema21": slow,
        "signal": signal,
        "updated_at": now_utc()
    }

    # Always monitor an existing position.
    if is_held_market:
        change = (
            prices[-1] / position["entry_price"]
        ) - 1

        if change <= -STOP_LOSS:
            close_position(state, prices[-1], "STOP LOSS")

        elif change >= TAKE_PROFIT:
            close_position(state, prices[-1], "TAKE PROFIT")

        elif fast < slow:
            close_position(state, prices[-1], "EMA EXIT")

        return snapshot

    # Do not open another position while one is active.
    if state["position"] is not None:
        return snapshot

    if not bullish_cross:
        return snapshot

    if state["cash"] < 1:
        return snapshot

    budget = state["cash"]
    entry_price = prices[-1] * (1 + SLIPPAGE)

    fee = budget * FEE_RATE
    quantity = (budget - fee) / entry_price

    state["cash"] = 0.0

    state["position"] = {
        "coin": market["coin"],
        "market_name": market["name"],
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": budget,
        "mark_price": market["price"],
        "entry_time": now_utc(),
        "last_price_update": now_utc()
    }

    state["trades"].append({
        "time": now_utc(),
        "coin": market["name"],
        "action": "BUY",
        "price": entry_price,
        "pnl": 0,
        "reason": "EMA BULLISH CROSS"
    })

    print(f"BUY SIGNAL: {market['name']}")

    return snapshot


def main():
    print("=" * 55)
    print("ADRI AI SPOT TRADER")
    print("MODE: SIMULATION ONLY - NO REAL ORDERS")
    print("=" * 55)

    state = load_state()

    # Retrieve all eligible markets.
    all_markets = get_markets()

    # Select top five by trading volume.
    selected = all_markets[:MAX_MARKETS]

    # Always include the currently held market,
    # even if it is outside the top five.
    position = state["position"]

    if position:
        held = next(
            (
                m for m in all_markets
                if position_matches(position, m)
            ),
            None
        )

        if held and not any(
            position_matches(position, m)
            for m in selected
        ):
            selected.append(held)

    print(f"Markets selected: {len(selected)}")

    snapshots = []
    errors = []

    for market in selected:
        try:
            result = process_market(state, market)

            if result:
                snapshots.append(result)

        except Exception as error:
            message = f"{market['name']}: {error}"
            errors.append(message)
            print("Market error:", message)

    state["markets"] = snapshots
    state["scan_errors"] = errors
    state["last_scan"] = now_utc()
    state["updated_at"] = now_utc()
    state["scan_count"] += 1

    state["last_scan_status"] = (
        "SUCCESS" if not errors else "PARTIAL"
    )

    # Calculate current portfolio value.
    position_value = 0
    unrealized_pnl = 0

    if state["position"]:
        position = state["position"]

        mark_price = float(
            position.get(
                "mark_price",
                position["entry_price"]
            )
        )

        position_value = (
            position["quantity"] * mark_price
        )

        estimated_exit = mark_price * (1 - SLIPPAGE)
        estimated_proceeds = (
            position["quantity"]
            * estimated_exit
            * (1 - FEE_RATE)
        )

        unrealized_pnl = (
            estimated_proceeds - position["cost"]
        )

    equity = state["cash"] + position_value

    realized_pnl = sum(
        float(t.get("pnl", 0))
        for t in state["trades"]
        if t.get("action") == "SELL"
    )

    state["position_value"] = round(position_value, 8)
    state["unrealized_pnl"] = round(unrealized_pnl, 8)
    state["realized_pnl"] = round(realized_pnl, 8)
    state["equity"] = round(equity, 8)
    state["total_pnl"] = round(
        equity - INITIAL_CASH, 8
    )

    save_state(state)

    print("-" * 55)
    print(f"VIRTUAL CASH: ${state['cash']:.4f}")
    print(f"POSITION VALUE: ${position_value:.4f}")
    print(f"REALIZED P/L: ${realized_pnl:.4f}")
    print(f"UNREALIZED P/L: ${unrealized_pnl:.4f}")
    print(f"TOTAL EQUITY: ${equity:.4f}")
    print(f"TOTAL P/L: ${state['total_pnl']:.4f}")
    print(f"TOTAL TRADES: {len(state['trades'])}")
    print(f"SCAN COUNT: {state['scan_count']}")
    print(f"SCAN STATUS: {state['last_scan_status']}")
    print("PAPER TRADING SCAN COMPLETED")
    print("=" * 55)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"BOT ERROR: {error}")
        raise
