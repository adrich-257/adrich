
import json
import urllib.request
from datetime import datetime, timezone

API_URL = "https://api.hyperliquid.xyz/info"


def get_spot_data():
    payload = json.dumps({
        "type": "spotMetaAndAssetCtxs"
    }).encode("utf-8")

    request = urllib.request.Request(
        API_URL,
        data=payload,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def scan_spot():
    result = get_spot_data()

    if not isinstance(result, list) or len(result) != 2:
        raise ValueError("Unexpected Hyperliquid API response")

    metadata, contexts = result

    tokens = metadata["tokens"]
    markets = metadata["universe"]

    # Match tokens by their actual index
    token_map = {
        int(token["index"]): token
        for token in tokens
    }

    usdc_pairs = []

    for market in markets:
        token_indices = market.get("tokens", [])

        if len(token_indices) != 2:
            continue

        base_index = int(token_indices[0])
        quote_index = int(token_indices[1])

        if base_index not in token_map:
            continue

        if quote_index not in token_map:
            continue

        base = token_map[base_index]["name"]
        quote = token_map[quote_index]["name"]

        if quote != "USDC":
            continue

       
        # Match spot context using market index
        market_index = int(market["index"])

        if market_index < 0 or market_index >= len(contexts):
            continue

        context = contexts[market_index]

        price = context.get("midPx") or context.get("markPx")
        volume = context.get("dayNtlVlm") or 0

        if not price:
            continue

        try:
            price = float(price)
            volume = float(volume)
        except (ValueError, TypeError):
            continue

        if price <= 0:
            continue

        usdc_pairs.append({
            "pair": f"{base}/{quote}",
            "market_id": market.get("name", ""),
            "price": price,
            "volume": volume
        })


        usdc_pairs.append({
            "pair": f"{base}/{quote}",
            "market_id": market.get("name", ""),
            "price": float(price),
            "volume": float(volume)
        })

    usdc_pairs.sort(
        key=lambda item: item["volume"],
        reverse=True
    )

    print("=" * 60)
    print("HSA AI AUTO SPOT - MARKET SCANNER")
    print("MODE: READ ONLY - NO REAL TRADES")
    print("TIME:", datetime.now(timezone.utc).isoformat())
    print("=" * 60)

    print("TOTAL USDC SPOT MARKETS:", len(usdc_pairs))
    print()

    for item in usdc_pairs[:20]:
        print(
            f'{item["pair"]:20} '
            f'Price: {item["price"]:.8g} '
            f'Volume: ${item["volume"]:,.2f}'
        )

    if not usdc_pairs:
        raise RuntimeError("No valid USDC spot markets found")

    print()
    print("SCAN COMPLETED SUCCESSFULLY")
    print("NO ORDERS PLACED")


if __name__ == "__main__":
    scan_spot()
