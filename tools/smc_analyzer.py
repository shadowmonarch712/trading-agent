"""
SMC Analyzer — Smart Money Concepts + Traditional TA analysis engine.

Performs multi-timeframe analysis and generates structured trade setups.
"""

import json
import argparse
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import numpy as np
    import pandas as pd
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

BASE_DIR = Path(__file__).parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
MEMORY_FILE = BASE_DIR / ".claude" / "trade_memory.json"
ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"


def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)


def load_memory() -> dict:
    with open(MEMORY_FILE) as f:
        return json.load(f)


def candles_to_df(candles: list[dict]) -> "pd.DataFrame":
    df = pd.DataFrame(candles)
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", utc=True)
    df = df.sort_values("timestamp").reset_index(drop=True)
    return df


def find_swing_highs_lows(df: "pd.DataFrame", lookback: int = 5) -> tuple:
    """Detect swing highs and lows using a rolling window."""
    highs = []
    lows = []
    for i in range(lookback, len(df) - lookback):
        window_high = df["high"].iloc[i - lookback:i + lookback + 1]
        window_low = df["low"].iloc[i - lookback:i + lookback + 1]
        if df["high"].iloc[i] == window_high.max():
            highs.append({"index": i, "price": df["high"].iloc[i], "timestamp": df["timestamp"].iloc[i]})
        if df["low"].iloc[i] == window_low.min():
            lows.append({"index": i, "price": df["low"].iloc[i], "timestamp": df["timestamp"].iloc[i]})
    return highs, lows


def detect_bos_choch(df: "pd.DataFrame", swing_highs: list, swing_lows: list) -> dict:
    """
    Detect Break of Structure and Change of Character.
    Returns the most recent BOS/CHoCH with direction.
    """
    results = {"bos": [], "choch": []}
    if len(swing_highs) < 2 or len(swing_lows) < 2:
        return results

    # Check last N swings for BOS/CHoCH
    for i in range(1, min(5, len(swing_highs))):
        prev_high = swing_highs[-i - 1]["price"]
        curr_close = df["close"].iloc[-1]
        # Bullish BOS: recent close breaks above prior swing high
        if curr_close > prev_high:
            results["bos"].append({
                "type": "bullish_bos",
                "broken_level": prev_high,
                "index": swing_highs[-i - 1]["index"]
            })
            break

    for i in range(1, min(5, len(swing_lows))):
        prev_low = swing_lows[-i - 1]["price"]
        curr_close = df["close"].iloc[-1]
        # Bearish BOS: recent close breaks below prior swing low
        if curr_close < prev_low:
            results["bos"].append({
                "type": "bearish_bos",
                "broken_level": prev_low,
                "index": swing_lows[-i - 1]["index"]
            })
            break

    return results


def find_order_blocks(df: "pd.DataFrame", swing_highs: list, swing_lows: list) -> list:
    """
    Find Order Blocks: last opposing candle before a significant impulse move.
    Bullish OB = last bearish candle before bullish impulse.
    Bearish OB = last bullish candle before bearish impulse.
    """
    obs = []
    if len(df) < 10:
        return obs

    # Look back 50 candles for OB formation
    lookback = min(50, len(df) - 5)
    for i in range(len(df) - lookback, len(df) - 3):
        # Bullish OB: bearish candle followed by strong bullish move
        if df["close"].iloc[i] < df["open"].iloc[i]:  # bearish candle
            # Check if next 3 candles are strongly bullish
            next_move = df["close"].iloc[i + 3] - df["close"].iloc[i]
            candle_range = df["high"].iloc[i] - df["low"].iloc[i]
            if next_move > candle_range * 2:  # impulse = 2x candle range
                obs.append({
                    "type": "bullish",
                    "zone": [float(df["low"].iloc[i]), float(df["open"].iloc[i])],
                    "high": float(df["high"].iloc[i]),
                    "index": i,
                    "timestamp": str(df["timestamp"].iloc[i]),
                    "tested": False
                })

        # Bearish OB: bullish candle followed by strong bearish move
        if df["close"].iloc[i] > df["open"].iloc[i]:  # bullish candle
            next_move = df["close"].iloc[i + 3] - df["close"].iloc[i]
            candle_range = df["high"].iloc[i] - df["low"].iloc[i]
            if next_move < -candle_range * 2:
                obs.append({
                    "type": "bearish",
                    "zone": [float(df["close"].iloc[i]), float(df["high"].iloc[i])],
                    "low": float(df["low"].iloc[i]),
                    "index": i,
                    "timestamp": str(df["timestamp"].iloc[i]),
                    "tested": False
                })

    # Return most recent untested OBs
    obs.sort(key=lambda x: x["index"], reverse=True)
    return obs[:5]


def find_fvg(df: "pd.DataFrame") -> list:
    """
    Find Fair Value Gaps (imbalances).
    Bullish FVG: candle[1].low > candle[-1].high
    Bearish FVG: candle[1].high < candle[-1].low
    """
    fvgs = []
    for i in range(1, len(df) - 1):
        prev = df.iloc[i - 1]
        curr = df.iloc[i]
        nxt = df.iloc[i + 1]

        # Bullish FVG
        if nxt["low"] > prev["high"]:
            fvgs.append({
                "type": "bullish",
                "zone": [float(prev["high"]), float(nxt["low"])],
                "index": i,
                "timestamp": str(curr["timestamp"]),
                "filled": False
            })

        # Bearish FVG
        if nxt["high"] < prev["low"]:
            fvgs.append({
                "type": "bearish",
                "zone": [float(nxt["high"]), float(prev["low"])],
                "index": i,
                "timestamp": str(curr["timestamp"]),
                "filled": False
            })

    fvgs.sort(key=lambda x: x["index"], reverse=True)
    return fvgs[:5]


def find_equal_levels(df: "pd.DataFrame", tolerance_pct: float = 0.001) -> dict:
    """Find equal highs and lows (liquidity pools)."""
    highs = df["high"].values
    lows = df["low"].values
    equal_highs = []
    equal_lows = []

    for i in range(len(highs) - 5, len(highs)):
        for j in range(max(0, i - 20), i):
            if abs(highs[i] - highs[j]) / highs[i] < tolerance_pct:
                equal_highs.append(float((highs[i] + highs[j]) / 2))
            if abs(lows[i] - lows[j]) / lows[i] < tolerance_pct:
                equal_lows.append(float((lows[i] + lows[j]) / 2))

    return {
        "equal_highs": list(set(round(h, 5) for h in equal_highs)),
        "equal_lows": list(set(round(l, 5) for l in equal_lows))
    }


def determine_trend(df: "pd.DataFrame", swing_highs: list, swing_lows: list) -> str:
    """
    Determine trend direction using majority-vote swing structure.
    A single out-of-sequence swing no longer classifies the market as RANGING.
    Falls back to price position vs midpoint when swings are ambiguous.
    """
    if len(swing_highs) < 2 or len(swing_lows) < 2:
        return "RANGING"

    recent_highs = [s["price"] for s in swing_highs[-4:]]
    recent_lows  = [s["price"] for s in swing_lows[-4:]]

    # Count bullish vs bearish swings
    hh = sum(1 for i in range(1, len(recent_highs)) if recent_highs[i] > recent_highs[i - 1])
    hl = sum(1 for i in range(1, len(recent_lows))  if recent_lows[i]  > recent_lows[i - 1])
    lh = sum(1 for i in range(1, len(recent_highs)) if recent_highs[i] < recent_highs[i - 1])
    ll = sum(1 for i in range(1, len(recent_lows))  if recent_lows[i]  < recent_lows[i - 1])

    bull_score = hh + hl
    bear_score = lh + ll

    if bull_score > bear_score and bull_score >= 2:
        return "BULLISH"
    if bear_score > bull_score and bear_score >= 2:
        return "BEARISH"

    # Tie-break: compare price position vs structural midpoint
    high_anchor = max(recent_highs)
    low_anchor  = min(recent_lows)
    mid         = (high_anchor + low_anchor) / 2
    current     = float(df["close"].iloc[-1])

    if current > mid * 1.001:
        return "BULLISH"
    if current < mid * 0.999:
        return "BEARISH"
    return "RANGING"


def get_premium_discount_zones(swing_highs: list, swing_lows: list) -> dict:
    """Calculate premium/discount zones from most recent major swing."""
    if not swing_highs or not swing_lows:
        return {}

    recent_high = max(swing_highs[-5:], key=lambda x: x["price"])["price"]
    recent_low = min(swing_lows[-5:], key=lambda x: x["price"])["price"]
    mid = (recent_high + recent_low) / 2

    return {
        "swing_high": recent_high,
        "swing_low": recent_low,
        "equilibrium": mid,
        "premium_zone": [mid, recent_high],
        "discount_zone": [recent_low, mid]
    }


def score_setup(setup: dict) -> int:
    """Score a trade setup from 0-10 based on confluence factors."""
    score = 0
    confluence = setup.get("confluence", [])
    config = load_config()

    # Base scoring
    if "1d_trend_aligned" in confluence:
        score += 2
    if "4h_bos_confirmed" in confluence:
        score += 2
    if "bullish_ob_4h" in confluence or "bearish_ob_4h" in confluence:
        score += 2
    if "fvg_present" in confluence:
        score += 1
    if "liquidity_sweep" in confluence:
        score += 2
    if "choch_confirmation" in confluence:
        score += 1
    if "1d_discount_zone" in confluence or "1d_premium_zone" in confluence:
        score += 1
    if "equal_highs_swept" in confluence or "equal_lows_swept" in confluence:
        score += 1

    # R:R bonus
    rr = setup.get("risk_reward", 0)
    if rr >= 3.0:
        score += 1
    elif rr >= 2.0:
        score += 0

    # Penalize for recent failures
    memory = load_memory()
    symbol = setup.get("symbol", "")
    symbol_stats = memory.get("symbol_stats", {}).get(symbol, {})
    if symbol_stats.get("recent_losses", 0) >= 2:
        score -= 2

    return max(0, min(10, score))


def generate_setup_narrative(symbol: str, bias: str, analysis: dict, confluence: list) -> str:
    """Generate human-readable reasoning for a setup."""
    parts = []

    trend_1d = analysis.get("1D", {}).get("trend", "UNKNOWN")
    parts.append(f"Daily chart shows {trend_1d.lower()} structure.")

    if "4h_bos_confirmed" in confluence:
        parts.append("4H BOS confirmed the directional bias.")

    if "bullish_ob_4h" in confluence or "bearish_ob_4h" in confluence:
        ob_type = "bullish" if bias == "BULLISH" else "bearish"
        parts.append(f"Price is retesting the 4H {ob_type} order block — high-probability reversal zone.")

    if "fvg_present" in confluence:
        parts.append("A fair value gap (FVG) sits above/below the entry, acting as a price magnet.")

    if "liquidity_sweep" in confluence:
        parts.append("Liquidity was swept before entry, trapping retail traders on the wrong side.")

    if "choch_confirmation" in confluence:
        parts.append("15m CHoCH printed, confirming the lower-timeframe shift in momentum.")

    if "1d_discount_zone" in confluence:
        parts.append("Entry is in the 1D discount zone — ideal for long positions.")
    elif "1d_premium_zone" in confluence:
        parts.append("Entry is in the 1D premium zone — ideal for short positions.")

    return " ".join(parts)


def build_market_structure(symbol: str, candle_data: dict, live_price: float = 0.0) -> dict | None:
    """
    Compute full SMC structure for all three timeframes.
    Returns raw analysis dict always — used by both analyze_symbol() and structure-only dumps.
    """
    if not HAS_NUMPY:
        return None

    analysis = {}
    for tf in ["1D", "4H", "15"]:
        if tf not in candle_data or not candle_data[tf]:
            continue
        df = candles_to_df(candle_data[tf])
        swing_highs, swing_lows = find_swing_highs_lows(df)
        trend = determine_trend(df, swing_highs, swing_lows)
        bos_choch = detect_bos_choch(df, swing_highs, swing_lows)
        order_blocks = find_order_blocks(df, swing_highs, swing_lows)
        fvgs = find_fvg(df)
        liquidity = find_equal_levels(df)
        zones = get_premium_discount_zones(swing_highs, swing_lows)
        current_price = float(df["close"].iloc[-1])

        analysis[tf] = {
            "trend": trend,
            "current_price": current_price,
            "swing_highs": [s["price"] for s in swing_highs[-5:]],
            "swing_lows": [s["price"] for s in swing_lows[-5:]],
            "order_blocks": order_blocks[:3],
            "fvgs": fvgs[:3],
            "liquidity": liquidity,
            "zones": zones,
            "bos_choch": bos_choch
        }

    if not analysis.get("1D") or not analysis.get("4H") or not analysis.get("15"):
        return None

    price = live_price if live_price and live_price > 0 else analysis["15"]["current_price"]

    def trend_or_bos(tf_key: str) -> str:
        t = analysis[tf_key]["trend"]
        if t != "RANGING":
            return t
        bos_list = analysis[tf_key]["bos_choch"]["bos"]
        if bos_list:
            return "BULLISH" if bos_list[0]["type"] == "bullish_bos" else "BEARISH"
        return "RANGING"

    htf_trend = trend_or_bos("1D")
    mtf_trend = trend_or_bos("4H")
    ltf_trend = trend_or_bos("15")

    if htf_trend == "BULLISH" and mtf_trend in ("BULLISH", "RANGING"):
        bias = "BULLISH"
    elif htf_trend == "BEARISH" and mtf_trend in ("BEARISH", "RANGING"):
        bias = "BEARISH"
    elif htf_trend == "RANGING" and mtf_trend != "RANGING":
        bias = mtf_trend
    else:
        bias = "RANGING"

    return {
        "symbol": symbol,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "live_price": price,
        "bias": bias,
        "htf_trend": htf_trend,
        "mtf_trend": mtf_trend,
        "ltf_trend": ltf_trend,
        "1D": analysis["1D"],
        "4H": analysis["4H"],
        "15": analysis["15"],
    }


def analyze_symbol(symbol: str, candle_data: dict, live_price: float = 0.0) -> dict | None:
    """
    Full SMC multi-timeframe analysis for a symbol.
    candle_data: {"1D": [...candles], "4H": [...candles], "15": [...candles]}
    Returns a structured setup dict or None if no valid setup found.
    """
    if not HAS_NUMPY:
        return {"error": "numpy/pandas not installed. Run: pip install numpy pandas"}

    config = load_config()
    structure = build_market_structure(symbol, candle_data, live_price)
    if structure is None:
        return None

    analysis = {tf: structure[tf] for tf in ["1D", "4H", "15"]}

    if not analysis.get("1D") or not analysis.get("4H") or not analysis.get("15"):
        return None

    current_price = structure["live_price"]
    bias = structure["bias"]
    htf_trend = structure["htf_trend"]

    if bias == "RANGING":
        return None  # Genuinely directionless — skip

    # Build confluence list
    confluence = []

    if htf_trend == bias:
        confluence.append("1d_trend_aligned")

    if analysis["4H"]["bos_choch"]["bos"]:
        bos = analysis["4H"]["bos_choch"]["bos"][0]
        if (bias == "BULLISH" and bos["type"] == "bullish_bos") or \
           (bias == "BEARISH" and bos["type"] == "bearish_bos"):
            confluence.append("4h_bos_confirmed")

    # Check if price is near a 4H OB
    entry_zone = None
    stop_loss = None
    for ob in analysis["4H"]["order_blocks"]:
        if ob["type"] == "bullish" and bias == "BULLISH":
            ob_low, ob_high = ob["zone"]
            if ob_low * 0.997 < current_price < ob_high * 1.010:  # within 1%
                confluence.append("bullish_ob_4h")
                entry_zone = {"from": ob_low, "to": ob_high}
                stop_loss = round(ob_low * 0.998, 5)
                break
        elif ob["type"] == "bearish" and bias == "BEARISH":
            ob_low, ob_high = ob["zone"]
            if ob_low * 0.990 < current_price < ob_high * 1.003:  # within 1%
                confluence.append("bearish_ob_4h")
                entry_zone = {"from": ob_low, "to": ob_high}
                stop_loss = round(ob_high * 1.002, 5)
                break

    if not entry_zone:
        return None  # No OB entry zone found

    # Check for FVG
    for fvg in analysis["4H"]["fvgs"]:
        if fvg["type"] == ("bullish" if bias == "BULLISH" else "bearish"):
            confluence.append("fvg_present")
            break

    # Check for liquidity sweep on 15m
    liq = analysis["15"]["liquidity"]
    if bias == "BULLISH" and liq.get("equal_lows"):
        confluence.append("liquidity_sweep")
        confluence.append("equal_lows_swept")
    elif bias == "BEARISH" and liq.get("equal_highs"):
        confluence.append("liquidity_sweep")
        confluence.append("equal_highs_swept")

    # Check premium/discount zones
    zones_1d = analysis["1D"].get("zones", {})
    if zones_1d and bias == "BULLISH":
        disc_low, disc_high = zones_1d.get("discount_zone", [0, 0])
        if disc_low < current_price < disc_high:
            confluence.append("1d_discount_zone")
    elif zones_1d and bias == "BEARISH":
        prem_low, prem_high = zones_1d.get("premium_zone", [0, 0])
        if prem_low < current_price < prem_high:
            confluence.append("1d_premium_zone")

    # Check 15m CHoCH
    choch_15 = analysis["15"]["bos_choch"]
    if choch_15.get("bos"):
        confluence.append("choch_confirmation")

    # Validate minimum confluence
    if len(confluence) < config["analysis"]["min_confluence_count"]:
        return None

    # Calculate Take Profits
    swing_range = None
    if bias == "BULLISH":
        recent_high = max(analysis["1D"]["swing_highs"][-3:]) if analysis["1D"]["swing_highs"] else current_price * 1.01
        swing_range = recent_high - entry_zone["from"]
        tps = [
            {"level": round(entry_zone["from"] + swing_range * 0.33, 5), "label": "TP1 — 4H resistance"},
            {"level": round(entry_zone["from"] + swing_range * 0.66, 5), "label": "TP2 — 1D liquidity"},
            {"level": round(recent_high, 5), "label": "TP3 — 1D swing high"}
        ]
    else:
        recent_low = min(analysis["1D"]["swing_lows"][-3:]) if analysis["1D"]["swing_lows"] else current_price * 0.99
        swing_range = entry_zone["to"] - recent_low
        tps = [
            {"level": round(entry_zone["to"] - swing_range * 0.33, 5), "label": "TP1 — 4H support"},
            {"level": round(entry_zone["to"] - swing_range * 0.66, 5), "label": "TP2 — 1D liquidity"},
            {"level": round(recent_low, 5), "label": "TP3 — 1D swing low"}
        ]

    # Calculate R:R
    risk = abs(entry_zone["from"] - stop_loss) if bias == "BULLISH" else abs(stop_loss - entry_zone["to"])
    reward = abs(tps[1]["level"] - entry_zone["from"]) if bias == "BULLISH" else abs(entry_zone["to"] - tps[1]["level"])
    rr = round(reward / risk, 2) if risk > 0 else 0

    if rr < config["analysis"]["min_risk_reward"]:
        return None

    # Build setup
    setup_id = f"{symbol}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}"
    reasoning = generate_setup_narrative(symbol, bias, analysis, confluence)

    setup = {
        "id": setup_id,
        "symbol": symbol,
        "bias": bias,
        "score": 0,  # filled below
        "status": "PENDING",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "timeframe_analysis": {
            "1D": f"{analysis['1D']['trend']} structure. Swing range {analysis['1D']['zones'].get('swing_low','?')}–{analysis['1D']['zones'].get('swing_high','?')}.",
            "4H": f"{analysis['4H']['trend']} bias. OB at {entry_zone}. BOS: {bool(analysis['4H']['bos_choch']['bos'])}.",
            "15m": f"CHoCH: {bool(analysis['15']['bos_choch']['bos'])}. Liquidity swept: {'Yes' if 'liquidity_sweep' in confluence else 'No'}."
        },
        "entry_zone": entry_zone,
        "stop_loss": stop_loss,
        "take_profits": tps,
        "risk_reward": rr,
        "confluence": confluence,
        "reasoning": reasoning,
        "invalidation": f"{'4H close below' if bias == 'BULLISH' else '4H close above'} {stop_loss}",
        "gemini_drawing_instructions": {
            "support_levels": [ob["zone"][0] for ob in analysis["4H"]["order_blocks"] if ob["type"] == "bullish"][:3],
            "resistance_levels": [ob["zone"][1] for ob in analysis["4H"]["order_blocks"] if ob["type"] == "bearish"][:3],
            "order_blocks": analysis["4H"]["order_blocks"][:2],
            "fvgs": analysis["4H"]["fvgs"][:2],
            "liquidity_zones": {
                "equal_highs": analysis["1D"]["liquidity"]["equal_highs"],
                "equal_lows": analysis["1D"]["liquidity"]["equal_lows"]
            },
            "entry_zone": [entry_zone["from"], entry_zone["to"]],
            "sl": stop_loss,
            "tps": [tp["level"] for tp in tps]
        }
    }

    setup["score"] = score_setup(setup)

    if setup["score"] < config["analysis"]["min_score"]:
        return None

    return setup


def save_setup(setup: dict):
    """Add a new setup to active_setups.json."""
    if not ACTIVE_SETUPS_FILE.exists():
        data = {"setups": [], "last_scan": "", "session": ""}
    else:
        with open(ACTIVE_SETUPS_FILE) as f:
            data = json.load(f)

    # Remove existing setup for same symbol if any
    data["setups"] = [s for s in data["setups"] if s["symbol"] != setup["symbol"]]
    data["setups"].append(setup)
    data["last_scan"] = datetime.now(timezone.utc).isoformat()

    with open(ACTIVE_SETUPS_FILE, "w") as f:
        json.dump(data, f, indent=2)


def main():
    parser = argparse.ArgumentParser(description="SMC Analyzer")
    parser.add_argument("--symbol", required=True, help="Trading symbol, e.g. EURUSD")
    parser.add_argument("--data-file", help="Path to JSON file with candle data")
    parser.add_argument("--save", action="store_true", help="Save valid setup to active_setups.json")
    parser.add_argument("--dump-structure", metavar="PATH",
                        help="Always write market structure JSON to this path (even when no setup found)")
    args = parser.parse_args()

    if args.data_file:
        with open(args.data_file) as f:
            candle_data = json.load(f)
    else:
        print(f"[INFO] No data file provided. Use tradingview_client.py to fetch data first.")
        print(f"[INFO] Example: python tools/tradingview_client.py --symbol {args.symbol} --all-timeframes --output /tmp/data.json")
        return

    live_price = float(candle_data.pop("live_price", 0) or 0)
    print(f"\n[SMC Analyzer] Analyzing {args.symbol}... live_price={live_price}")

    # Always build structure — dump it regardless of setup validity
    structure = build_market_structure(args.symbol, candle_data, live_price=live_price)
    if args.dump_structure and structure:
        Path(args.dump_structure).write_text(json.dumps(structure, indent=2, default=str))
        print(f"[Structure] Written to {args.dump_structure}")

    setup = analyze_symbol(args.symbol, candle_data, live_price=live_price)

    if setup:
        print(f"\n✅ VALID SETUP FOUND")
        print(json.dumps(setup, indent=2))
        if args.save:
            save_setup(setup)
            print(f"\n[Saved] Setup written to active_setups.json")
    else:
        print(f"\n⛔ No valid setup for {args.symbol} — confluence insufficient or no alignment")


if __name__ == "__main__":
    main()
