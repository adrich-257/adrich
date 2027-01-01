
import json
import os
import time
import math
import statistics
import urllib.request
from datetime import datetime, timezone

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
            "User-Agent": "ADRI-HYPE-PaperTrader/2.0"
        },
        method="POST"
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


# =========================
# STATE
# =========================

def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "cash": INITIAL_CASH,
            "position": None,
            "trades": [],
            "oi_history": {},
            "funding_cache": {},
            "scan_count": 0,
            "initial_capital": INITIAL_CASH
        }

    with open(STATE_FILE, "r", encoding="utf-8") as f:
        state = json.load(f)

    if not isinstance(state, dict):
        raise ValueError("State bukan JSON object. File tidak diubah.")

    cash = number(state.get("cash"))
    if cash is None or cash < 0:
        raise ValueError("Saldo tidak valid. State tidak diubah.")

    if not isinstance(state.get("trades", []), list):
        raise ValueError("Riwayat transaksi tidak valid.")

    state.setdefault("position", None)
    state.setdefault("trades", [])
    state.setdefault("oi_history", {})
    state.setdefault("funding_cache", {})
    state.setdefault("scan_count", 0)

    if not isinstance(state["oi_history"], dict):
        state["oi_history"] = {}

    if not isinstance(state["funding_cache"], dict):
        state["funding_cache"] = {}

    return state


def save_state(state):
    temp = STATE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, STATE_FILE)


# =========================
# RSI
# =========================

def calculate_rsi(closes, period=RSI_PERIOD):
    if len(closes) < period + 1:
        raise ValueError("Data candle belum cukup untuk RSI.")

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period
        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


# =========================
# SPOT MARKET
# =========================

def get_hype_spot():
    result = api({"type": "spotMetaAndAssetCtxs"})

    if not isinstance(result, list) or len(result) != 2:
        raise RuntimeError("Respons spot Hyperliquid tidak valid.")

    metadata, contexts = result

    tokens = {
        int(token["index"]): token.get("name")
        for token in metadata.get("tokens", [])
        if "index" in token
    }

    for index, market in enumerate(metadata.get("universe", [])):
        ids = market.get("tokens", [])

        if len(ids) != 2:
            continue

        if (
            tokens.get(int(ids[0])) != SPOT_BASE
            or tokens.get(int(ids[1])) != SPOT_QUOTE
        ):
            continue

        if index >= len(contexts):
            raise RuntimeError("Konteks harga HYPE tidak tersedia.")

        context = contexts[index]
        price = (
            number(context.get("midPx"))
            or number(context.get("markPx"))
        )

        if price is None or price <= 0:
            raise RuntimeError("Harga HYPE tidak valid.")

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

    raise RuntimeError("Pasar spot HYPE/USDC tidak ditemukan.")


# =========================
# PERPETUAL OI / FUNDING
# =========================

def get_hype_perp():
    result = api({"type": "metaAndAssetCtxs"})

    if not isinstance(result, list) or len(result) != 2:
        raise RuntimeError("Respons perpetual tidak valid.")

    metadata, contexts = result

    for market, context in zip(
        metadata.get("universe", []), contexts
    ):
        if market.get("name") == PERP_COIN:
            oi = number(context.get("openInterest"))
            funding = number(context.get("funding"))

            if oi is None or funding is None:
                raise RuntimeError("OI/Funding HYPE tidak tersedia.")

            return {"oi": oi, "funding": funding}

    raise RuntimeError("HYPE perpetual tidak ditemukan.")


# =========================
# CANDLES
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
        raise RuntimeError("Data candle tidak tersedia.")

    completed = []

    for candle in result:
        close_time = number(candle.get("T"))
        open_time = number(candle.get("t"))

        if (
            close_time is not None
            and open_time is not None
            and close_time < end_time
        ):
            completed.append(candle)

    completed.sort(key=lambda x: int(x["t"]))

    if len(completed) < RSI_PERIOD + 2:
        raise RuntimeError("Candle 15m belum mencukupi.")

    return completed


def detect_engulfing(data):
    previous = data[-2]
    current = data[-1]

    po = float(previous["o"])
    pc = float(previous["c"])
    co = float(current["o"])
    cc = float(current["c"])

    bullish = (
        pc < po
        and cc > co
        and co <= pc
        and cc >= po
    )

    bearish = (
        pc > po
        and cc < co
        and co >= pc
        and cc <= po
    )

    return bullish, bearish, int(current["t"])


# =========================
# OI HISTORY - LEGACY SAFE
# =========================

def normalize_oi_item(item):
    """
    Membaca format lama maupun baru.
    Format waktu yang diterima:
    time, timestamp, t, atau datetime.
    """

    if not isinstance(item, dict):
        return None

    raw_time = (
        item.get("time")
        or item.get("timestamp")
        or item.get("t")
        or item.get("datetime")
    )

    raw_oi = (
        item.get("oi")
        or item.get("openInterest")
        or item.get("open_interest")
    )

    oi = number(raw_oi)
    if oi is None or oi <= 0:
        return None

    timestamp = None

    if isinstance(raw_time, str):
        try:
            timestamp = int(
                datetime.fromisoformat(
                    raw_time.replace("Z", "+00:00")
                ).timestamp() * 1000
            )
        except ValueError:
            timestamp = number(raw_time)

    else:
        timestamp = number(raw_time)

    if timestamp is None:
        return None

    timestamp = int(timestamp)

    # Deteksi timestamp dalam detik, bukan milidetik.
    if timestamp < 100000000000:
        timestamp *= 1000

    return {"time": timestamp, "oi": oi}


def update_oi_history(state, current_oi):
    history = state["oi_history"].get(PERP_COIN, [])

    if not isinstance(history, list):
        history = []

    normalized = []

    for item in history:
        clean = normalize_oi_item(item)
        if clean is not None:
            normalized.append(clean)

    normalized.sort(key=lambda x: x["time"])

    current_time = now_ms()

    if (
        not normalized
        or current_time - normalized[-1]["time"] >= 60000
    ):
        normalized.append({
            "time": current_time,
            "oi": float(current_oi)
        })

    cutoff = current_time - 72 * 3600 * 1000

    normalized = [
        item for item in normalized
        if item["time"] >= cutoff
    ]

    state["oi_history"][PERP_COIN] = normalized[-500:]


def calculate_oi_change(state, minutes):
    history = state["oi_history"].get(PERP_COIN, [])

    if not isinstance(history, list):
        return None

    clean = []

    for item in history:
        normalized = normalize_oi_item(item)
        if normalized is not None:
            clean.append(normalized)

    clean.sort(key=lambda x: x["time"])

    if len(clean) < 2:
        return None

    target_time = now_ms() - minutes * 60000
    tolerance = 20 if minutes == 60 else 45

    candidates = [
        item for item in clean
        if abs(item["time"] - target_time)
        <= tolerance * 60000
    ]

    if not candidates:
        return None

    previous = min(
        candidates,
        key=lambda x: abs(x["time"] - target_time)
    )

    current = clean[-1]

    if previous["oi"] <= 0:
        return None

    return (
        current["oi"] / previous["oi"] - 1
    ) * 100


# =========================
# FUNDING FILTER
# =========================

def funding_filter(state, current_rate):
    cache = state["funding_cache"].get(PERP_COIN, {})

    if not isinstance(cache, dict):
        cache = {}

    fetched_at = number(cache.get("fetched_at"), 0)

    if now_ms() - fetched_at > 6 * 3600 * 1000:
        history = api({
            "type": "fundingHistory",
            "coin": PERP_COIN,
            "startTime": now_ms() - 7 * 24 * 3600 * 1000,
            "endTime": now_ms()
        })

        rates = [
            number(item.get("fundingRate"))
            for item in history
            if isinstance(item, dict)
            and number(item.get("fundingRate")) is not None
        ]

        cache = {
            "fetched_at": now_ms(),
            "rates": rates[-200:]
        }

        state["funding_cache"][PERP_COIN] = cache

    rates = [
        number(x) for x in cache.get("rates", [])
        if number(x) is not None
    ]

    if len(rates) < 12:
        return True, "WARMUP", None

    ordered = sorted(rates)
    percentile_90 = ordered[
        int(0.90 * (len(ordered) - 1))
    ]

    median = statistics.median(rates)
    mad = statistics.median([
        abs(x - median) for x in rates
    ]) or 1e-12

    limit = max(percentile_90, median + 3 * mad)
    allowed = current_rate <= limit

    return (
        allowed,
        "OK" if allowed else "EXTREME_POSITIVE_FUNDING",
        limit
    )


# =========================
# TRADE RECORD
# =========================

def record_trade(
    state, action, price, quantity, pnl, reason, stage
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
    cash = float(state["cash"])
    budget = cash * 0.5

    if budget <= 0:
        return False

    execution_price = market["price"] * (1 + SLIPPAGE)

    quantity = (
        budget * (1 - FEE_RATE) / execution_price
    )

    state["cash"] = cash - budget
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
        state, "BUY", execution_price,
        quantity, 0, reason, stage
    )
    return True


# =========================
# SELL
# =========================

def sell_hype(
    state, market, fraction, reason, stage
):
    position = state.get("position")

    if not position:
        return False

    old_quantity = float(position["quantity"])
    old_cost = float(position["cost"])

    if old_quantity <= 0:
        return False

    quantity = old_quantity * fraction
    execution_price = market["price"] * (1 - SLIPPAGE)

    proceeds = (
        quantity * execution_price * (1 - FEE_RATE)
    )

    allocated_cost = old_cost * quantity / old_quantity
    pnl = proceeds - allocated_cost

    state["cash"] = float(state["cash"]) + proceeds

    record_trade(
        state, "SELL", execution_price,
        quantity, pnl, reason, stage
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

    closes = [float(c["c"]) for c in data]
    rsi = calculate_rsi(closes)

    bullish, bearish, candle_time = detect_engulfing(data)

    oi_1h = calculate_oi_change(state, 60)
    oi_4h = calculate_oi_change(state, 240)

    funding_ok, funding_status, funding_limit = (
        funding_filter(state, perp["funding"])
    )

    # Warmup OI tidak memblokir pembelian.
    # OI negatif yang sudah tersedia memblokir pembelian.
    oi_ok = (
        (oi_1h is None or oi_1h > 0)
        and (oi_4h is None or oi_4h >= 0)
    )

    snapshot = {
        "name": "HYPE/USDC",
        "coin": market["coin"],
        "price": market["price"],
        "volume_24h": market["volume_24h"],
        "rsi14": round(rsi, 4),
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
        "signal": "WAIT"
    }

    position = state.get("position")

    if position:
        position.setdefault("entry_stage", 1)
        position.setdefault("exit_stage", 0)
        position.setdefault("last_exit_candle_time", None)

        position["mark_price"] = market["price"]

        entry_stage = int(position["entry_stage"])
        exit_stage = int(position["exit_stage"])

        # BUY tahap kedua hanya satu kali.
        if (
            entry_stage == 1
            and rsi <= BUY_RSI_SECOND
            and bullish
            and oi_ok
            and funding_ok
        ):
            if buy_hype(
                state, market, 2,
                "RSI<=20 + BULLISH_ENGULFING + OI/FUNDING"
            ):
                snapshot["signal"] = "BUY_STAGE_2"

        # SELL tahap pertama.
        elif (
            exit_stage == 0
            and rsi >= SELL_RSI_FIRST
            and bearish
        ):
            sell_hype(
                state, market, 0.5,
                "RSI>=70 + BEARISH_ENGULFING", 1
            )

            if state.get("position"):
                state["position"]["last_exit_candle_time"] = candle_time

            snapshot["signal"] = "SELL_STAGE_1"

        # SELL tahap kedua.
        elif (
            exit_stage == 1
            and rsi >= SELL_RSI_SECOND
            and bearish
        ):
            sell_hype(
                state, market, 0.5,
                "RSI>=80 + BEARISH_ENGULFING", 2
            )

            if state.get("position"):
                state["position"]["last_exit_candle_time"] = candle_time

            snapshot["signal"] = "SELL_STAGE_2"

        # Jual sisa posisi pada bearish engulfing baru.
        elif (
            exit_stage == 2
            and bearish
            and candle_time > int(
                position.get("last_exit_candle_time") or 0
            )
        ):
            sell_hype(
                state, market, 1.0,
                "FINAL EXIT: NEW BEARISH ENGULFING AFTER SELL 2",
                3
            )
            snapshot["signal"] = "FINAL_EXIT_REMAINING_HYPE"

        current = state.get("position")
        snapshot["entry_stage"] = (
            current.get("entry_stage") if current else entry_stage
        )
        snapshot["exit_stage"] = (
            current.get("exit_stage") if current else exit_stage
        )
        return snapshot

    # BUY tahap pertama.
    if (
        rsi <= BUY_RSI_FIRST
        and bullish
        and oi_ok
        and funding_ok
    ):
        if buy_hype(
            state, market, 1,
            "RSI<=30 + BULLISH_ENGULFING + OI/FUNDING"
        ):
            snapshot["signal"] = "BUY_STAGE_1"

    return snapshot


# =========================
# MAIN
# =========================

def main():
    print("ADRI AI SPOT TRADER — HYPE/USDC ONLY")
    print("PAPER MODE — LIVE TRADING DISABLED")

    state = load_state()

    position = state.get("position")

    # Jangan mengubah posisi lama yang jelas bukan HYPE.
    if position:
        market_name = position.get("market_name")
        coin = str(position.get("coin", ""))

        if (
            market_name not in (None, "HYPE/USDC")
            and coin not in ("HYPE", "HYPE/USDC", "@107")
        ):
            state["last_scan"] = utc_now()
            state["last_scan_status"] = (
                "BLOCKED_NON_HYPE_LEGACY_POSITION"
            )
            state["scan_errors"] = [
                "Posisi lama non-HYPE dipertahankan."
            ]
            save_state(state)
            print("BLOCKED: posisi lama non-HYPE dipertahankan.")
            return

    errors = []
    snapshots = []

    try:
        market = get_hype_spot()

        print(
            f"Spot: {market['name']} | "
            f"API coin: {market['coin']} | "
            f"Price: {market['price']}"
        )

        perp = get_hype_perp()

        print(
            f"HYPE Perpetual OI: {perp['oi']} | "
            f"Funding: {perp['funding']}"
        )

        # Memperbaiki/menormalkan data OI lama sebelum kalkulasi.
        update_oi_history(state, perp["oi"])

        snapshot = run_strategy(state, market, perp)
        snapshots.append(snapshot)

        print(
            f"RSI(14): {snapshot['rsi14']} | "
            f"Bullish Engulfing: {snapshot['bullish_engulfing']} | "
            f"Bearish Engulfing: {snapshot['bearish_engulfing']}"
        )

        print(
            f"OI 1h: {snapshot['oi_change_1h']}% | "
            f"OI 4h: {snapshot['oi_change_4h']}% | "
            f"Funding: {snapshot['funding_status']}"
        )

        print(f"Signal: {snapshot['signal']}")

    except Exception as error:
        errors.append(f"{type(error).__name__}: {error}")
        print("HYPE SCAN ERROR: " + errors[-1])

    state["markets"] = snapshots
    state["scan_errors"] = errors
    state["last_scan"] = utc_now()
    state["updated_at"] = utc_now()
    state["scan_count"] = int(state.get("scan_count", 0)) + 1
    state["last_scan_status"] = (
        "SUCCESS" if not errors else "ERROR"
    )

    state["strategy"] = {
        "name": "ADRI RSI Staged HYPE",
        "asset": "HYPE/USDC",
        "timeframe": TIMEFRAME,
        "rsi_period": RSI_PERIOD,
        "buy_rsi_levels": [BUY_RSI_FIRST, BUY_RSI_SECOND],
        "sell_rsi_levels": [SELL_RSI_FIRST, SELL_RSI_SECOND],
        "buy_allocation": "50% cash, then 50% remaining cash",
        "sell_allocation": "50%, then 50% remaining position",
        "final_exit": "New Bearish Engulfing after SELL stage 2",
        "stop_loss": False,
        "mode": "PAPER_ONLY",
        "real_trading_enabled": False
    }

    # =========================
    # ACCOUNTING
    # =========================

    position_value = 0.0
    unrealized_pnl = 0.0

    position = state.get("position")

    if position:
        mark_price = number(
            position.get("mark_price"),
            number(position.get("entry_price"), 0.0)
        )
        quantity = number(position.get("quantity"), 0.0)
        cost = number(position.get("cost"), 0.0)

        position_value = quantity * mark_price

        estimated_exit_value = (
            quantity
            * mark_price
            * (1 - SLIPPAGE)
            * (1 - FEE_RATE)
        )

        unrealized_pnl = estimated_exit_value - cost

    realized_pnl = sum(
        number(trade.get("pnl"), 0.0)
        for trade in state["trades"]
        if isinstance(trade, dict)
        and trade.get("action") == "SELL"
    )

    # Simpan modal awal jika belum ada.
    # Rumus ini mempertahankan rekonsiliasi saldo dan transaksi.
    if state.get("initial_capital") is None:
        open_cost = (
            number(state["position"].get("cost"), 0.0)
            if state.get("position")
            else 0.0
        )

        state["initial_capital"] = round(
            float(state["cash"]) + open_cost - realized_pnl,
            8
        )

    equity = float(state["cash"]) + position_value

    state.update({
        "position_value": round(position_value, 8),
        "unrealized_pnl": round(unrealized_pnl, 8),
        "realized_pnl": round(realized_pnl, 8),
        "equity": round(equity, 8),
        "total_pnl": round(
            equity - float(state["initial_capital"]), 8
        )
    })

    save_state(state)

    print(
        f"Cash: ${state['cash']:.4f} | "
        f"Position value: ${position_value:.4f} | "
        f"Equity: ${equity:.4f}"
    )

    print(
        f"Realized P/L: ${realized_pnl:.4f} | "
        f"Unrealized P/L: ${unrealized_pnl:.4f}"
    )

    print(
        f"Scan status: {state['last_scan_status']} | State saved."
    )


if __name__ == "__main__":
    main()
