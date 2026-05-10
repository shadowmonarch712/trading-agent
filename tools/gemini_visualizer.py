"""
Gemini Visualizer — Sends structured instructions to Gemini CLI for chart drawing
and setup monitoring. Handles Claude↔Gemini communication protocol.
"""

import json
import argparse
import subprocess
import sys
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"
LOGS_DIR = BASE_DIR / "logs"


def _clear_chart_with_retry(symbol: str, retries: int = 3, settle: float = 2.5):
    """Clear all TradingView drawings, retrying on failure, then wait for chart to settle."""
    sys.path.insert(0, str(BASE_DIR))
    from tools.tradingview_client import clear_chart

    for attempt in range(1, retries + 1):
        print(f"[Chart] Clearing chart for {symbol} (attempt {attempt}/{retries})...")
        ok = clear_chart()
        if ok:
            print(f"[Chart] ✅ Chart cleared.")
            break
        if attempt < retries:
            print(f"[Chart] ⚠️  Clear failed, retrying in 2s...")
            time.sleep(2)
    else:
        print(f"[Chart] ⚠️  Could not confirm clear after {retries} attempts — proceeding anyway.")

    time.sleep(settle)  # let TradingView finish processing the clear before Gemini draws


def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)


def load_active_setups() -> list[dict]:
    if not ACTIVE_SETUPS_FILE.exists():
        return []
    with open(ACTIVE_SETUPS_FILE) as f:
        data = json.load(f)
    return data.get("setups", [])


def _ts_to_unix(ts) -> int:
    """Convert a timestamp (string or number) to unix seconds."""
    try:
        if isinstance(ts, (int, float)):
            return int(ts)
        dt = datetime.fromisoformat(str(ts).replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return int(datetime.now(timezone.utc).timestamp())


def _x2() -> int:
    """Right edge for rectangles: 2 days into the future so they always extend past current bar."""
    return int((datetime.now(timezone.utc) + timedelta(days=2)).timestamp())


def _ob_calls(obs: list, x2: int) -> str:
    """Generate explicit draw_shape rectangle calls for order blocks."""
    lines = []
    for o in obs:
        lo, hi = sorted([o["zone"][0], o["zone"][1]])
        x1 = _ts_to_unix(o.get("timestamp", 0)) or int(datetime.now(timezone.utc).timestamp())
        color = "#FF2222" if o["type"] == "bearish" else "#22AA22"
        fill  = "#FF222244" if o["type"] == "bearish" else "#22AA2244"
        label = f"{o['type'].upper()} OB"
        overrides = json.dumps({"linecolor": color, "linewidth": 2,
                                "fillBackground": True, "backgroundColor": fill})
        lines.append(
            f'draw_shape(shape="rectangle", '
            f'point={{"time":{x1},"price":{hi}}}, '
            f'point2={{"time":{x2},"price":{lo}}}, '
            f'overrides=\'{overrides}\', '
            f'text="{label}")'
        )
    return "\n".join(lines) if lines else "  (none)"


def _fvg_calls(fvgs: list, x2: int) -> str:
    """Generate explicit draw_shape rectangle calls for FVGs."""
    lines = []
    for f in fvgs:
        lo, hi = sorted([f["zone"][0], f["zone"][1]])
        x1 = _ts_to_unix(f.get("timestamp", 0)) or int(datetime.now(timezone.utc).timestamp())
        color = "#FF6666" if f["type"] == "bearish" else "#66FF66"
        fill  = "#FF666622" if f["type"] == "bearish" else "#66FF6622"
        label = f"{f['type'].upper()} FVG"
        overrides = json.dumps({"linecolor": color, "linewidth": 1,
                                "fillBackground": True, "backgroundColor": fill})
        lines.append(
            f'draw_shape(shape="rectangle", '
            f'point={{"time":{x1},"price":{hi}}}, '
            f'point2={{"time":{x2},"price":{lo}}}, '
            f'overrides=\'{overrides}\', '
            f'text="{label}")'
        )
    return "\n".join(lines) if lines else "  (none)"


def _hline_call(price: float, color: str, label: str, dashed: bool = False) -> str:
    overrides = json.dumps({"linecolor": color, "linewidth": 2,
                            "linestyle": 2 if dashed else 0})
    return (f'draw_shape(shape="horizontal_line", '
            f'point={{"time":1,"price":{price}}}, '
            f'overrides=\'{overrides}\', '
            f'text="{label}")')


def _zone_rect_call(lo: float, hi: float, x1: int, x2: int,
                    fill: str, border: str, label: str) -> str:
    overrides = json.dumps({"linecolor": border, "linewidth": 1,
                            "fillBackground": True, "backgroundColor": fill})
    return (f'draw_shape(shape="rectangle", '
            f'point={{"time":{x1},"price":{hi}}}, '
            f'point2={{"time":{x2},"price":{lo}}}, '
            f'overrides=\'{overrides}\', '
            f'text="{label}")')


def build_draw_prompt(setup: dict) -> str:
    """Build exact draw_shape call list for a confirmed trade setup."""
    gi   = setup.get("gemini_drawing_instructions", {})
    symbol = setup["symbol"]
    bias   = setup["bias"]
    entry  = gi.get("entry_zone", [])
    sl     = gi.get("sl")
    tps    = gi.get("tps", [])
    obs    = gi.get("order_blocks", [])
    fvgs   = gi.get("fvgs", [])
    liq    = gi.get("liquidity_zones", {})
    eq_highs = liq.get("equal_highs", [])
    eq_lows  = liq.get("equal_lows", [])

    x2 = _x2()
    # x1 for entry/zone: use the earliest OB timestamp or 30 days ago
    x1_entry = min((_ts_to_unix(o.get("timestamp", 0)) for o in obs), default=0) or \
               int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp())

    calls = []

    # OB rectangles
    calls.append("# --- ORDER BLOCKS (filled rectangles) ---")
    calls.append(_ob_calls(obs, x2))

    # FVG rectangles
    calls.append("# --- FAIR VALUE GAPS (filled rectangles) ---")
    calls.append(_fvg_calls(fvgs, x2))

    # Entry zone rectangle
    if len(entry) == 2:
        calls.append("# --- ENTRY ZONE (amber rectangle) ---")
        calls.append(_zone_rect_call(min(entry), max(entry), x1_entry, x2,
                                     "#FFAA0044", "#FFAA00", "ENTRY ZONE"))

    # Horizontal lines — SL, TPs, liquidity  (dashed for SL, solid for TP)
    calls.append("# --- STOP LOSS ---")
    if sl:
        calls.append(_hline_call(sl, "#FF0000", "STOPLOSS HERE", dashed=False))

    calls.append("# --- TAKE PROFITS ---")
    for i, tp in enumerate(tps[:3], 1):
        calls.append(_hline_call(tp, "#00CC44", f"TARGET PROFIT TP{i}", dashed=False))

    calls.append("# --- LIQUIDITY (one line each) ---")
    if eq_highs:
        calls.append(_hline_call(max(eq_highs), "#4488FF", "BSL", dashed=True))
    if eq_lows:
        calls.append(_hline_call(min(eq_lows), "#FF8844", "SSL", dashed=True))

    calls_str = "\n".join(calls)

    return f"""You are drawing a {symbol} SMC trade setup on TradingView.

STEP 1 — Call draw_clear to remove all existing drawings. If it fails, continue anyway — the chart was already cleared by the system before this prompt.

STEP 2 — Make the following draw_shape tool calls IN ORDER. Each line is one tool call — call them exactly as written, do not reformat or combine them.

SETUP: {bias} | Score: {setup.get('score','?')}/10 | R:R: {setup.get('risk_reward','?')}:1

{calls_str}

After all calls are done, reply in this exact format (5 lines only):
STATUS: DRAWN / PARTIAL / FAILED
VALID: YES/NO — one sentence
RISK: [main invalidation level]
CONFIDENCE: [X/10]
NOTE: [one observation]"""


def build_structure_prompt(structure: dict) -> str:
    """Build exact draw_shape call list for structure-only visualization (no setup)."""
    symbol = structure["symbol"]
    bias   = structure["bias"]
    price  = structure["live_price"]
    htf    = structure.get("htf_trend", bias)
    mtf    = structure.get("mtf_trend", bias)

    tf4h = structure.get("4H", {})
    tf1d = structure.get("1D", {})

    obs_4h  = tf4h.get("order_blocks", [])
    fvgs_4h = tf4h.get("fvgs", [])
    zones_1d = tf1d.get("zones", {})
    liq_1d   = tf1d.get("liquidity", {})
    eq_highs = liq_1d.get("equal_highs", [])
    eq_lows  = liq_1d.get("equal_lows", [])
    bos_4h   = tf4h.get("bos_choch", {}).get("bos", [])

    x2 = _x2()
    # x1 for premium/discount zones: 60 days ago so they span the visible chart history
    x1_zone = int((datetime.now(timezone.utc) - timedelta(days=60)).timestamp())

    zone_prem = zones_1d.get("premium_zone", [])
    zone_disc = zones_1d.get("discount_zone", [])
    equil     = zones_1d.get("equilibrium", price)
    bsl = max(eq_highs) if eq_highs else None
    ssl = min(eq_lows)  if eq_lows  else None
    bos_level = bos_4h[0]["broken_level"] if bos_4h else None

    nearest_ob, nearest_dist_pct = None, float("inf")
    for o in obs_4h:
        mid = (o["zone"][0] + o["zone"][1]) / 2
        d   = abs(price - mid) / price * 100
        if d < nearest_dist_pct:
            nearest_dist_pct, nearest_ob = d, mid

    calls = []

    # Premium / Discount zones — very transparent large rectangles
    calls.append("# --- PREMIUM / DISCOUNT ZONES (1D context) ---")
    if zone_prem and len(zone_prem) == 2:
        calls.append(_zone_rect_call(zone_prem[0], zone_prem[1], x1_zone, x2,
                                     "#FF111133", "#FF3333", "PREMIUM (1D)"))
    if zone_disc and len(zone_disc) == 2:
        calls.append(_zone_rect_call(zone_disc[0], zone_disc[1], x1_zone, x2,
                                     "#11FF1133", "#33FF33", "DISCOUNT (1D)"))

    # OB rectangles with timestamps
    calls.append("# --- 4H ORDER BLOCKS (filled rectangles) ---")
    calls.append(_ob_calls(obs_4h, x2))

    # FVG rectangles with timestamps
    calls.append("# --- 4H FAIR VALUE GAPS (filled rectangles) ---")
    calls.append(_fvg_calls(fvgs_4h, x2))

    # Horizontal lines — minimal set, no swing high/low clusters
    calls.append("# --- KEY LEVELS (horizontal lines only) ---")
    calls.append(_hline_call(equil, "#888888", "EQ", dashed=True))
    if bsl:
        calls.append(_hline_call(bsl, "#4488FF", "BSL (Liquidity)", dashed=True))
    if ssl:
        calls.append(_hline_call(ssl, "#FF8844", "SSL (Liquidity)", dashed=True))
    if bos_level:
        calls.append(_hline_call(bos_level, "#FFAA00", "BOS", dashed=True))
    calls.append(_hline_call(price, "#FFFFFF", f"PRICE {price}", dashed=False))

    calls_str = "\n".join(calls)

    return f"""You are drawing a STRUCTURE-ONLY chart analysis for {symbol} on TradingView.

STEP 1 — Call draw_clear to remove all existing drawings. If it fails, continue anyway — the chart was already cleared by the system before this prompt.

STEP 2 — Make the following draw_shape tool calls IN ORDER. Each line is one tool call — call them exactly as written, do not reformat or combine them.

CONTEXT: {bias} bias | 1D: {htf} | 4H: {mtf} | Price: {price} | No trade setup — price not at entry zone.

{calls_str}

After all calls are done, reply in this exact format (5 lines only):
STATUS: DRAWN / PARTIAL / FAILED
BIAS: {bias} — one sentence on why
NEAREST_OB: {f'{nearest_ob:.5f}' if nearest_ob else 'none'}
DISTANCE_TO_OB: {f'{nearest_dist_pct:.2f}%' if nearest_ob else 'N/A'}
NOTE: [one observation about why no trade setup exists right now]"""


def visualize_structure(symbol: str, structure_file: str, config: dict) -> dict:
    """Send structure-only drawing instructions to Gemini when no setup was found."""
    try:
        with open(structure_file) as f:
            structure = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        return {"error": f"Cannot read structure file: {e}"}

    _clear_chart_with_retry(symbol)
    print(f"[Gemini] Drawing structure for {symbol} (no trade setup)...")
    prompt = build_structure_prompt(structure)
    response = call_gemini(prompt, config)

    LOGS_DIR.mkdir(exist_ok=True)
    log_file = LOGS_DIR / f"gemini_structure_{symbol}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.txt"
    log_file.write_text(f"PROMPT:\n{prompt}\n\nRESPONSE:\n{response}")

    return {"symbol": symbol, "mode": "structure_only", "response": response, "logged_to": str(log_file)}


def build_monitor_prompt(setup: dict, current_price: float) -> str:
    """Build a monitoring prompt for Gemini to assess setup proximity."""
    entry = setup.get("entry_zone", {})
    entry_from = entry.get("from", 0)
    entry_to = entry.get("to", 0)
    sl = setup.get("stop_loss", 0)
    tps = setup.get("take_profits", [])

    # Calculate distances
    price_in_entry = entry_from <= current_price <= entry_to
    dist_to_entry = min(abs(current_price - entry_from), abs(current_price - entry_to))
    dist_pct = (dist_to_entry / current_price) * 100 if current_price > 0 else 0

    sl_hit = (setup["bias"] == "BULLISH" and current_price <= sl) or \
             (setup["bias"] == "BEARISH" and current_price >= sl)

    tp1_hit = False
    if tps:
        tp1 = tps[0]["level"]
        tp1_hit = (setup["bias"] == "BULLISH" and current_price >= tp1) or \
                  (setup["bias"] == "BEARISH" and current_price <= tp1)

    prompt = f"""You are monitoring a live trade setup. Assess current market conditions.

## Setup Being Monitored
- ID: {setup.get('id', '?')}
- Symbol: {setup.get('symbol', '?')}
- Bias: {setup.get('bias', '?')}
- Created: {setup.get('created_at', '?')}

## Price Levels
- Current Price: {current_price}
- Entry Zone: {entry_from} – {entry_to}
- Stop Loss: {sl}
- Take Profits: {[tp['level'] for tp in tps]}

## Current Status
- In Entry Zone: {price_in_entry}
- Distance to Entry: {round(dist_pct, 4)}%
- SL Hit: {sl_hit}
- TP1 Hit: {tp1_hit}

## Your Task
1. Assess if setup structure is still valid
2. Check if price action shows entry confirmation signals
3. Check for any invalidation signals (e.g., strong opposing candle through OB)
4. Recommend action: WAIT | ENTER | INVALIDATE | PARTIAL_TP

Respond in this exact JSON format:
{{
  "symbol": "{setup.get('symbol', '?')}",
  "setup_id": "{setup.get('id', '?')}",
  "current_price": {current_price},
  "in_entry_zone": {str(price_in_entry).lower()},
  "distance_percent": {round(dist_pct, 4)},
  "sl_hit": {str(sl_hit).lower()},
  "tp1_hit": {str(tp1_hit).lower()},
  "structure_valid": true/false,
  "action": "WAIT/ENTER/INVALIDATE/PARTIAL_TP",
  "confidence": 1-10,
  "notes": "brief observation"
}}"""

    return prompt


def call_gemini(prompt: str, config: dict) -> str:
    """Execute Gemini CLI with the given prompt."""
    gemini_cmd = config["gemini"]["cli_command"]
    model = config["gemini"]["model"]

    try:
        result = subprocess.run(
            [gemini_cmd, "--model", model, "-p", prompt],
            capture_output=True, text=True, timeout=300,
            env={**os.environ, "TERM": "dumb"}
        )
        if result.returncode == 0:
            output = result.stdout.strip()
            return output if output else result.stderr.strip()
        else:
            error = result.stderr.strip()
            print(f"[Gemini] Error: {error}", file=sys.stderr)
            return f"GEMINI_ERROR: {error}"
    except FileNotFoundError:
        return "GEMINI_NOT_FOUND: Install Gemini CLI (npm install -g @google/gemini-cli or pip install google-generativeai)"
    except subprocess.TimeoutExpired:
        return "GEMINI_TIMEOUT: Request took too long"
    except Exception as e:
        return f"GEMINI_EXCEPTION: {e}"


def visualize_setup(symbol: str, config: dict) -> dict:
    """Send a setup to Gemini for visualization and return confirmation."""
    setups = load_active_setups()
    setup = next((s for s in setups if s["symbol"] == symbol), None)

    if not setup:
        return {"error": f"No active setup found for {symbol}"}

    _clear_chart_with_retry(symbol)
    print(f"[Gemini] Sending {symbol} setup for visualization...")
    prompt = build_draw_prompt(setup)
    response = call_gemini(prompt, config)

    LOGS_DIR.mkdir(exist_ok=True)
    log_file = LOGS_DIR / f"gemini_viz_{symbol}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.txt"
    log_file.write_text(f"PROMPT:\n{prompt}\n\nRESPONSE:\n{response}")

    return {"symbol": symbol, "response": response, "logged_to": str(log_file)}


def monitor_setup(symbol: str, current_price: float, config: dict) -> dict:
    """Ask Gemini to assess a setup's current status."""
    setups = load_active_setups()
    setup = next((s for s in setups if s["symbol"] == symbol and s["status"] in ("PENDING", "ACTIVE")), None)

    if not setup:
        return {"symbol": symbol, "status": "NO_SETUP"}

    prompt = build_monitor_prompt(setup, current_price)
    response = call_gemini(prompt, config)

    # Try to parse Gemini's JSON response
    try:
        # Extract JSON block if present
        import re
        json_match = re.search(r'\{[^{}]*\}', response, re.DOTALL)
        if json_match:
            report = json.loads(json_match.group())
        else:
            report = {"symbol": symbol, "raw_response": response, "action": "WAIT"}
    except json.JSONDecodeError:
        report = {"symbol": symbol, "raw_response": response, "action": "WAIT"}

    return report


def run_full_monitor(config: dict) -> list[dict]:
    """Monitor all active setups and return status reports."""
    setups = load_active_setups()
    if not setups:
        print("[Monitor] No active setups to monitor.")
        return []

    # Import here to avoid circular
    sys.path.insert(0, str(BASE_DIR))
    from tools.tradingview_client import get_current_price

    reports = []
    print(f"\n[Monitor] Checking {len(setups)} active setup(s)...")

    for setup in setups:
        if setup.get("status") not in ("PENDING", "ACTIVE"):
            continue

        symbol = setup["symbol"]
        current_price = get_current_price(symbol)
        print(f"  [{symbol}] Current price: {current_price}")

        report = monitor_setup(symbol, current_price, config)
        reports.append(report)

        # Print monitoring report
        print(f"\n  ─── {symbol} Monitor Report ───")
        print(f"  Price     : {report.get('current_price', current_price)}")
        print(f"  In Entry  : {report.get('in_entry_zone', '?')}")
        print(f"  Distance  : {report.get('distance_percent', '?')}%")
        print(f"  SL Hit    : {report.get('sl_hit', False)}")
        print(f"  TP1 Hit   : {report.get('tp1_hit', False)}")
        print(f"  Action    : {report.get('action', 'WAIT')}")
        print(f"  Notes     : {report.get('notes', '')}")

    return reports


def main():
    parser = argparse.ArgumentParser(description="Gemini Visualizer")
    parser.add_argument("--symbol", help="Symbol to visualize/monitor")
    parser.add_argument("--setup", help="Path to setup JSON file")
    parser.add_argument("--visualize", action="store_true", help="Send setup to Gemini for drawing")
    parser.add_argument("--structure-file", metavar="PATH",
                        help="Draw structure-only analysis from this JSON file (no setup required)")
    parser.add_argument("--monitor", action="store_true", help="Monitor all active setups")
    parser.add_argument("--price", type=float, help="Override current price for monitoring")
    args = parser.parse_args()

    config = load_config()

    if args.monitor:
        reports = run_full_monitor(config)
        print(json.dumps(reports, indent=2))
    elif args.structure_file and args.symbol:
        result = visualize_structure(args.symbol, args.structure_file, config)
        print(f"\n[Gemini Structure — {args.symbol}]")
        print(result.get("response", "No response"))
    elif args.visualize and args.symbol:
        result = visualize_setup(args.symbol, config)
        print(f"\n[Gemini Visualization — {args.symbol}]")
        print(result.get("response", "No response"))
    elif args.symbol and args.price:
        report = monitor_setup(args.symbol, args.price, config)
        print(json.dumps(report, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
