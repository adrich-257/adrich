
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

    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))

def scan_spot():
    result = get_spot_data()

    metadata = result[0]
    contexts = result[1]

    tokens = metadata["tokens"]
    markets = metadata["universe"]

    usdc_pairs = []

    for market, context in zip(markets, contexts):
        token_indices = market.get("tokens", [])

        if len(token_indices) != 2:
            continue

        base = tokens[token_indices[0]]["name"]
        quote = tokens[token_indices[1]]["name"]

        if quote != "USDC":
            continue

        price = context.get("midPx") or context.get("markPx")
        volume = context.get("dayNtlVlm")

        if not price:
            continue

        usdc_pairs.append({
            "pair": market["name"],
            "price": float(price),
            "volume_24h": float(volume or 0)
        })

    usdc_pairs.sort(
        key=lambda item: item["volume_24h"],
        reverse=True
    )

    print("=" * 55)
    print("HSA AI AUTO SPOT - MARKET SCANNER")
    print("MODE: READ ONLY - NO REAL TRADES")
    print("TIME:", datetime.now(timezone.utc).isoformat())
    print("=" * 55)

    print("USDC SPOT MARKETS FOUND:", len(usdc_pairs))
    print()

    for item in usdc_pairs[:20]:
        print(
            f'{item["pair"]:20} '
            f'Price: {item["price"]:<15g} '
            f'Volume: ${item["volume_24h"]:,.2f}'
        )

    print()
    print("SCAN COMPLETE - NO ORDERS PLACED")

if __name__ == "__main__":
    try:
        scan_spot()
    except Exception as error:
        print("SCAN ERROR:", error)
