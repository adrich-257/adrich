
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
            return json.load(f)

    return {
        "cash": INITIAL_CASH,
        "position": None,
        "trades": [],
        "last_scan": None
    }


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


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

        # Only USDC quote markets
        if len(tokens) != 2 or tokens[1] != 0:
            continue

        index = market["index"]
        name = market["name"]

        coin = name if market.get("isCanonical") else f"@{index}"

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
    )[:MAX_MARKETS]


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


def close_position(state, price, reason):
    position = state["position"]

    exit_price = price * (1 - SLIPPAGE)
    proceeds = position["quantity"] * exit_price
    fee = proceeds * FEE_RATE
    net_proceeds = proceeds - fee

    pnl = net_proceeds - position["cost"]
    state["cash"] += net_proceeds

    state["trades"].append({
        "time": datetime.now(timezone.utc).isoformat(),
        "coin": position["coin"],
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
    candles = get_candles(market["coin"])

    # Need sufficient completed candles
    if len(candles) < 30:
        return

    # Ignore the newest possibly incomplete candle
    candles = candles[:-1]

    prices = [float(c["c"]) for c in candles]

    fast = ema(prices, 9)
    slow = ema(prices, 21)

    previous_fast = ema(prices[:-1], 9)
    previous_slow = ema(prices[:-1], 21)

    price = prices[-1]

    print(
        f"{market['name']} | Price: {price} | "
        f"EMA9: {fast:.6f} | EMA21: {slow:.6f}"
    )

    position = state["position"]

    if position and position["coin"] == market["name"]:
        change = price / position["entry_price"] - 1

        if change <= -STOP_LOSS:
            close_position(state, price, "STOP LOSS")
        elif change >= TAKE_PROFIT:
            close_position(state, price, "TAKE PROFIT")
        elif fast < slow:
            close_position(state, price, "EMA EXIT")

        return

    if position is not None:
        return

    bullish_cross = (
        previous_fast <= previous_slow
        and fast > slow
        and price > slow
    )

    if not bullish_cross:
        return

    if state["cash"] < 1:
        return

    budget = state["cash"]
    entry_price = price * (1 + SLIPPAGE)
    fee = budget * FEE_RATE
    quantity = (budget - fee) / entry_price

    state["cash"] = 0.0

    state["position"] = {
        "coin": market["name"],
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": budget,
        "entry_time": datetime.now(timezone.utc).isoformat()
    }

    state["trades"].append({
        "time": datetime.now(timezone.utc).isoformat(),
        "coin": market["name"],
        "action": "BUY",
        "price": entry_price,
        "pnl": 0,
        "reason": "EMA BULLISH CROSS"
    })

    print(f"BUY SIGNAL: {market['name']}")


def main():
    print("=" * 55)
    print("HSA AI SPOT PAPER TRADER")
    print("MODE: SIMULATION ONLY - NO REAL ORDERS")
    print("=" * 55)

    state = load_state()
    markets = get_markets()

    print(f"Markets selected: {len(markets)}")

    for market in markets:
        try:
            process_market(state, market)
        except Exception as error:
            print(f"Market error {market['name']}: {error}")

    state["last_scan"] = datetime.now(
        timezone.utc
    ).isoformat()

    position_value = 0

    if state["position"]:
        position = state["position"]
        matching = next(
            (m for m in markets
             if m["name"] == position["coin"]),
            None
        )

        if matching:
            position_value = (
                position["quantity"] * matching["price"]
            )
        else:
            position_value = position["cost"]

    equity = state["cash"] + position_value
    pnl = equity - INITIAL_CASH

    save_state(state)

    print("-" * 55)
    print(f"VIRTUAL CASH: ${state['cash']:.4f}")
    print(f"POSITION VALUE: ${position_value:.4f}")
    print(f"TOTAL EQUITY: ${equity:.4f}")
    print(f"TOTAL P/L: ${pnl:.4f}")
    print(f"TOTAL TRADES: {len(state['trades'])}")
    print("PAPER TRADING SCAN COMPLETED")
    print("=" * 55)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"BOT ERROR: {error}")
        raise
