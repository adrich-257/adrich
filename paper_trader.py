
import json
import os
import time
import math
import urllib.request
import statistics
from datetime import datetime, timezone

# ADRI AI SPOT TRADER — PAPER ONLY
# No order endpoint, wallet signing, or real trading.

API = "https://api.hyperliquid.xyz/info"

INITIAL_CASH = 10.0
FEE_RATE = 0.001
SLIPPAGE = 0.001

STOP_LOSS = 0.03
TP_ACTIVATION = 0.06
TRAILING_DISTANCE = 0.02

MAX_MARKETS = 5
STATE_FILE = "paper_state.json"

OI_KEEP_MS = 72 * 3600 * 1000
FUNDING_LOOKBACK_MS = 7 * 24 * 3600 * 1000


def now_ms():
    return int(time.time() * 1000)


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def num(x, default=None):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def api(payload):
    req = urllib.request.Request(
        API,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "ADRI-PaperTrader/2.1"
        },
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def ema(values, period):
    if len(values) < period:
        return None

    alpha = 2 / (period + 1)
    result = float(values[0])

    for value in values[1:]:
        result = alpha * float(value) + (1 - alpha) * result

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        b - a
        for a, b in zip(
            values[-period - 1:-1],
            values[-period:]
        )
    ]

    gains = sum(max(x, 0) for x in changes) / period
    losses = sum(max(-x, 0) for x in changes) / period

    if losses == 0 and gains > 0:
        return 100.0

    if losses == 0:
        return 50.0

    return 100 - (100 / (1 + gains / losses))


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            s = json.load(f)

        if not isinstance(s, dict):
            raise ValueError("Invalid state JSON; aborting")
    else:
        s = {
            "cash": INITIAL_CASH,
            "position": None,
            "trades": [],
            "last_scan": None
        }

    # Additive migration.
    # Existing cash, position and trade history are preserved.
    defaults = {
        "cash": INITIAL_CASH,
        "position": None,
        "trades": [],
        "last_scan": None,
        "markets": [],
        "scan_count": 0,
        "scan_errors": [],
        "last_scan_status": "NOT STARTED",
        "oi_history": {},
        "funding_cache": {},
        "strategy": {}
    }

    for key, value in defaults.items():
        s.setdefault(
            key,
            value.copy() if isinstance(value, (dict, list)) else value
        )

    if not isinstance(s["trades"], list):
        raise ValueError("Invalid trades; refusing to overwrite")

    return s


def save_state(s):
    tmp = STATE_FILE + ".tmp"

    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())

    os.replace(tmp, STATE_FILE)


def spot_markets():
    meta, contexts = api({"type": "spotMetaAndAssetCtxs"})

    by_coin = {
        x.get("coin"): x
        for x in contexts
        if x.get("coin")
    }

    output = []

    for market in meta.get("universe", []):
        if len(market.get("tokens", [])) != 2:
            continue

        if market["tokens"][1] != 0:
            continue

        name = market.get("name", "")

        coin = (
            name
            if market.get("isCanonical")
            else "@" + str(market.get("index"))
        )

        context = by_coin.get(coin, {})

        price = num(context.get("midPx"))
        volume = num(context.get("dayNtlVlm"), 0)

        if price and price > 0 and volume >= 10000:
            output.append({
                "name": name,
                "coin": coin,
                "base": name.split("/")[0].split("-")[0],
                "price": price,
                "volume": volume
            })

    return sorted(
        output,
        key=lambda x: x["volume"],
        reverse=True
    )


def perp_contexts():
    meta, contexts = api({"type": "metaAndAssetCtxs"})
    output = {}

    for market, context in zip(
        meta.get("universe", []),
        contexts
    ):
        name = market.get("name")
        funding = num(context.get("funding"))
        oi = num(context.get("openInterest"))
        price = num(context.get("markPx"))

        if (
            name
            and funding is not None
            and oi is not None
            and price
            and price > 0
        ):
            output[name] = {
                "funding": funding,
                "oi": oi,
                "mark": price,
                "oi_usd": oi * price
            }

    return output


def candles(coin, interval="15m", count=240):
    end = now_ms()
    minutes = {"15m": 15, "1h": 60}.get(interval, 15)

    data = api({
        "type": "candleSnapshot",
        "req": {
            "coin": coin,
            "interval": interval,
            "startTime": end - count * minutes * 60000,
            "endTime": end
        }
    })

    return sorted(data, key=lambda x: x["t"]) if isinstance(data, list) else []


def patterns(cs):
    if len(cs) < 3:
        return []

    previous = cs[-2]
    current = cs[-1]

    previous_open = float(previous["o"])
    previous_close = float(previous["c"])

    open_price = float(current["o"])
    high = float(current["h"])
    low = float(current["l"])
    close = float(current["c"])

    body = abs(close - open_price)
    candle_range = max(high - low, 1e-12)

    lower_wick = min(open_price, close) - low
    upper_wick = high - max(open_price, close)

    found = []

    if (
        previous_close < previous_open
        and close > open_price
        and open_price <= previous_close
        and close >= previous_open
    ):
        found.append("BULLISH_ENGULFING")

    if (
        close > open_price
        and lower_wick >= 2 * max(body, 1e-12)
        and upper_wick <= 0.6 * max(body, 1e-12)
    ):
        found.append("BULLISH_PIN_BAR")

    if (
        close > open_price
        and body / candle_range >= 0.60
        and (high - close) / candle_range <= 0.20
    ):
        found.append("BULLISH_MOMENTUM")

    return found


def record_oi(s, perps):
    timestamp = now_ms()

    for coin, context in perps.items():
        rows = s["oi_history"].setdefault(coin, [])

        rows.append({
            "t": timestamp,
            "oi": context["oi"],
            "notional": context["oi_usd"]
        })

        s["oi_history"][coin] = [
            x for x in rows
            if x["t"] >= timestamp - OI_KEEP_MS
        ][-400:]


def oi_pct(s, coin, window_min):
    rows = s["oi_history"].get(coin, [])

    if len(rows) < 2:
        return None

    target = now_ms() - window_min * 60000

    if window_min == 60:
        lower, upper = 55, 75
    else:
        lower, upper = 225, 255

    timestamp = now_ms()

    options = [
        x for x in rows
        if timestamp - upper * 60000
        <= x["t"]
        <= timestamp - lower * 60000
    ]

    if not options:
        return None

    old = min(
        options,
        key=lambda x: abs(x["t"] - target)
    )

    latest = rows[-1]

    if old["oi"] <= 0:
        return None

    return (latest["oi"] / old["oi"] - 1) * 100


def adaptive_funding(s, coin, current):
    item = s["funding_cache"].get(coin, {})

    if now_ms() - item.get("fetched_at", 0) > 6 * 3600000:
        rows = api({
            "type": "fundingHistory",
            "coin": coin,
            "startTime": now_ms() - FUNDING_LOOKBACK_MS,
            "endTime": now_ms()
        })

        rates = [
            num(x.get("fundingRate"))
            for x in rows
            if num(x.get("fundingRate")) is not None
        ]

        item = {
            "fetched_at": now_ms(),
            "rates": rates[-200:]
        }

        s["funding_cache"][coin] = item

    rates = item.get("rates", [])

    if len(rates) < 24:
        return False, "FUNDING_WARMUP", None

    ordered = sorted(rates)
    p90 = ordered[int(0.90 * (len(ordered) - 1))]

    median = statistics.median(rates)

    mad = statistics.median([
        abs(x - median)
        for x in rates
    ]) or 1e-12

    cap = max(p90, median + 3 * mad)

    return (
        current <= cap,
        "FUNDING_OK" if current <= cap else "FUNDING_EXTREME",
        cap
    )


def matches(position, market):
    return bool(position) and (
        market["coin"] in {
            str(position.get("coin", "")),
            str(position.get("market_name", ""))
        }
        or market["name"] in {
            str(position.get("coin", "")),
            str(position.get("market_name", ""))
        }
    )


def close_pos(s, price, reason):
    p = s["position"]

    exit_price = price * (1 - SLIPPAGE)
    proceeds = (
        p["quantity"]
        * exit_price
        * (1 - FEE_RATE)
    )

    pnl = proceeds - p["cost"]

    s["cash"] += proceeds

    s["trades"].append({
        "time": now_utc(),
        "coin": p.get("market_name", p["coin"]),
        "action": "SELL",
        "price": exit_price,
        "pnl": round(pnl, 6),
        "reason": reason
    })

    s["position"] = None


def process(s, market, perps):
    cs = candles(market["coin"])

    if len(cs) < 60:
        return None

    # Discard incomplete candle.
    cs = cs[:-1]

    closes = [
        float(x["c"])
        for x in cs
    ]

    fast = ema(closes, 9)
    slow = ema(closes, 21)

    previous_fast = ema(closes[:-1], 9)
    previous_slow = ema(closes[:-1], 21)

    rsi_value = rsi(closes)
    candle_patterns = patterns(cs)

    cross = (
        previous_fast <= previous_slow
        and fast > slow
        and closes[-1] > slow
    )

    rsi_ok = (
        rsi_value is not None
        and 50 <= rsi_value <= 68
    )

    perp = perps.get(market["base"])

    oi_1h = oi_pct(s, market["base"], 60)
    oi_4h = oi_pct(s, market["base"], 240)

    funding_ok = False
    funding_status = "NO_PERP_DATA"
    funding_cap = None

    if perp:
        (
            funding_ok,
            funding_status,
            funding_cap
        ) = adaptive_funding(
            s,
            market["base"],
            perp["funding"]
        )

    oi_ready = (
        oi_1h is not None
        and oi_4h is not None
    )

    oi_ok = (
        oi_ready
        and oi_1h > 0
        and oi_4h > 0
    )

    candle_ok = bool(candle_patterns)

    entry = (
        cross
        and fast > slow
        and rsi_ok
        and candle_ok
        and oi_ok
        and funding_ok
    )

    snapshot = {
        "name": market["name"],
        "coin": market["coin"],
        "base": market["base"],
        "price": market["price"],
        "volume": market["volume"],
        "ema9": fast,
        "ema21": slow,
        "rsi14": rsi_value,
        "candle_patterns": candle_patterns,
        "candle_ok": candle_ok,
        "oi_change_1h": oi_1h,
        "oi_change_4h": oi_4h,
        "oi_status": (
            "CONFIRMED"
            if oi_ok
            else "WARMUP" if not oi_ready
            else "NOT_BULLISH"
        ),
        "funding_rate": perp["funding"] if perp else None,
        "funding_cap": funding_cap,
        "funding_status": funding_status,
        "signal": "BUY_CANDIDATE" if entry else "WAIT",
        "updated_at": now_utc()
    }

    if matches(s["position"], market):
        p = s["position"]

        current = float(market["price"])
        entry_price = float(p["entry_price"])

        p["mark_price"] = current
        p["last_price_update"] = now_utc()

        # Legacy position compatibility.
        p.setdefault("highest_price", entry_price)
        p.setdefault("trailing_active", False)
        p.setdefault("trailing_stop", None)

        change = current / entry_price - 1

        # Initial stop loss.
        if change <= -STOP_LOSS:
            close_pos(s, current, "STOP LOSS")

        else:
            highest = max(
                float(p.get("highest_price") or entry_price),
                current
            )

            p["highest_price"] = highest

            # Activate trailing after +6%.
            if change >= TP_ACTIVATION:
                p["trailing_active"] = True

            if p["trailing_active"]:
                candidate = highest * (1 - TRAILING_DISTANCE)

                old_stop = p.get("trailing_stop")

                if old_stop is None:
                    p["trailing_stop"] = candidate
                else:
                    p["trailing_stop"] = max(
                        float(old_stop),
                        candidate
                    )

                if current <= float(p["trailing_stop"]):
                    close_pos(s, current, "TRAILING STOP")

            elif fast < slow:
                close_pos(s, current, "EMA EXIT")

        return snapshot

    # Only one open position allowed.
    if s["position"] is not None:
        return snapshot

    if not entry or s["cash"] < 1:
        return snapshot

    budget = float(s["cash"])

    entry_price = closes[-1] * (1 + SLIPPAGE)

    quantity = (
        budget * (1 - FEE_RATE)
        / entry_price
    )

    s["cash"] = 0.0

    s["position"] = {
        "coin": market["coin"],
        "market_name": market["name"],
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": budget,
        "mark_price": market["price"],
        "entry_time": now_utc(),
        "last_price_update": now_utc(),
        "highest_price": entry_price,
        "trailing_active": False,
        "trailing_stop": None
    }

    s["trades"].append({
        "time": now_utc(),
        "coin": market["name"],
        "action": "BUY",
        "price": entry_price,
        "pnl": 0,
        "reason": (
            "EMA+RSI+CANDLE_ALL+"
            "OI_1H_4H+ADAPTIVE_FUNDING"
        )
    })

    return snapshot


def main():
    print(
        "ADRI AI SPOT TRADER — "
        "CONSERVATIVE PAPER ONLY — REAL TRADING OFF"
    )

    s = load_state()

    spots = spot_markets()
    perps = perp_contexts()

    record_oi(s, perps)

    selected = spots[:MAX_MARKETS]

    if s["position"]:
        held = next(
            (
                m for m in spots
                if matches(s["position"], m)
            ),
            None
        )

        if held and held not in selected:
            selected.append(held)

    snapshots = []
    errors = []

    for market in selected:
        try:
            result = process(s, market, perps)

            if result:
                snapshots.append(result)

        except Exception as error:
            errors.append(
                f'{market["name"]}: {error}'
            )

    s["markets"] = snapshots
    s["scan_errors"] = errors
    s["last_scan"] = now_utc()
    s["updated_at"] = now_utc()

    s["scan_count"] = (
        int(s.get("scan_count", 0)) + 1
    )

    s["last_scan_status"] = (
        "SUCCESS" if not errors else "PARTIAL"
    )

    s["strategy"] = {
        "name": "ADRI Conservative",
        "mode": "PAPER_ONLY",
        "oi_windows": ["1h", "4h"],
        "candle_confirmation": "all-patterns",
        "funding": "adaptive",
        "rsi": "14 (50-68)",
        "stop_loss_pct": STOP_LOSS,
        "tp_activation_pct": TP_ACTIVATION,
        "trailing_distance_pct": TRAILING_DISTANCE,
        "tp_mode": "DYNAMIC_TRAILING",
        "real_trading_enabled": False
    }

    position_value = 0.0
    unrealized = 0.0

    if s["position"]:
        p = s["position"]

        mark = float(
            p.get("mark_price", p["entry_price"])
        )

        position_value = p["quantity"] * mark

        unrealized = (
            p["quantity"]
            * mark
            * (1 - SLIPPAGE)
            * (1 - FEE_RATE)
            - p["cost"]
        )

    equity = float(s["cash"]) + position_value

    realized = sum(
        float(t.get("pnl", 0))
        for t in s["trades"]
        if t.get("action") == "SELL"
    )

    # Preserve original starting capital.
    # Infer it once for legacy state files.
    initial_capital = s.get("initial_capital")

    if initial_capital is None:
        open_cost = (
            float(s["position"]["cost"])
            if s["position"]
            else 0.0
        )

        initial_capital = (
            float(s["cash"])
            + open_cost
            - realized
        )

        s["initial_capital"] = round(
            initial_capital,
            8
        )

    s.update({
        "position_value": round(position_value, 8),
        "unrealized_pnl": round(unrealized, 8),
        "realized_pnl": round(realized, 8),
        "equity": round(equity, 8),
        "total_pnl": round(
            equity - float(initial_capital),
            8
        )
    })

    save_state(s)

    print(
        f"Cash ${s['cash']:.4f} | "
        f"Equity ${equity:.4f} | "
        f"Trades {len(s['trades'])} | "
        f"{s['last_scan_status']}"
    )


if __name__ == "__main__":
    main()
