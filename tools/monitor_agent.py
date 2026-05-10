"""
Monitor Agent — One monitoring cycle for all active setups.

Handles:
  - TP1/2/3 detection → notify + move SL progressively
  - SL hit → close setup + notify
  - Entry zone entered → mark ACTIVE + notify
  - Missed entry (price ran away) → invalidate + notify
  - Approaching entry → screenshot → Gemini visual analysis → Claude confirmation
  - Heartbeat notification every cycle
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"
CONFIG_FILE        = BASE_DIR / "config.json"
LOGS_DIR           = BASE_DIR / "logs"


# ── Helpers ──────────────────────────────────────────────────────────────────

def _load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)

def _load_setups() -> list:
    if not ACTIVE_SETUPS_FILE.exists():
        return []
    with open(ACTIVE_SETUPS_FILE) as f:
        return json.load(f).get("setups", [])

def _save_setups(setups: list):
    data = {"setups": setups, "last_scan": datetime.now(timezone.utc).isoformat(), "session": ""}
    with open(ACTIVE_SETUPS_FILE, "w") as f:
        json.dump(data, f, indent=2)

def _notify(ntype: str, message: str, symbol: str = None):
    cmd = ["python3", str(BASE_DIR / "tools" / "notify.py"), "--type", ntype, "--message", message]
    if symbol:
        cmd += ["--symbol", symbol]
    try:
        subprocess.run(cmd, timeout=15, capture_output=True)
    except Exception as e:
        print(f"[notify] Error: {e}", file=sys.stderr)

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── Price fetching ────────────────────────────────────────────────────────────

def _get_price(symbol: str) -> float:
    """
    Fetch live price for symbol by switching the chart to it briefly.
    quote_get reads from the current chart's bars — must be on the right symbol.
    """
    try:
        from tools.tradingview_client import MCPClient
        client = MCPClient()
        if not client.connect():
            return 0.0
        try:
            client.call_tool("chart_set_symbol", {"symbol": symbol}, timeout=12)
            time.sleep(2.0)   # let chart load the new symbol
            result = client.call_tool("quote_get", {}, timeout=10)
            if result:
                price = result.get("last") or result.get("close") or 0.0
                return float(price)
            return 0.0
        finally:
            client.disconnect()
    except Exception as e:
        print(f"[monitor] Price fetch failed for {symbol}: {e}", file=sys.stderr)
        return 0.0


# ── Status check (pure math) ─────────────────────────────────────────────────

def _check(setup: dict, price: float) -> dict:
    entry      = setup.get("entry_zone", {})
    ef, et     = entry.get("from", 0), entry.get("to", 0)
    sl         = setup.get("stop_loss", 0)
    tps        = setup.get("take_profits", [])
    bias       = setup.get("bias", "BULLISH")
    be_price   = setup.get("breakeven_price")   # set after TP1 hit
    tp1_done   = setup.get("tp1_hit", False)
    tp2_done   = setup.get("tp2_hit", False)

    in_entry  = ef <= price <= et
    dist      = min(abs(price - ef), abs(price - et))
    dist_pct  = round(dist / price * 100, 4) if price > 0 else 999.0

    def tp_level(i):
        if i >= len(tps):
            return None
        t = tps[i]
        return t["level"] if isinstance(t, dict) else t

    sl_hit  = (bias == "BULLISH" and price <= sl) or (bias == "BEARISH" and price >= sl)
    tp1_hit = not tp1_done and (
        (bias == "BULLISH" and price >= (tp_level(0) or 1e9)) or
        (bias == "BEARISH" and price <= (tp_level(0) or -1))
    ) if tp_level(0) else False
    tp2_hit = tp1_done and not tp2_done and (
        (bias == "BULLISH" and price >= (tp_level(1) or 1e9)) or
        (bias == "BEARISH" and price <= (tp_level(1) or -1))
    ) if tp_level(1) else False
    tp3_hit = tp1_done and tp2_done and (
        (bias == "BULLISH" and price >= (tp_level(2) or 1e9)) or
        (bias == "BEARISH" and price <= (tp_level(2) or -1))
    ) if tp_level(2) else False

    # Missed entry: price has moved significantly PAST the entry in the wrong direction
    # For BULLISH: price dropped far below entry_from (entry was above and price never reached it)
    # For BEARISH: price rallied far above entry_to (entry was below and price never reached it)
    status = setup.get("status", "PENDING")
    missed = False
    if status == "PENDING" and not in_entry:
        threshold_pct = 0.5   # 0.5% away from far edge of entry zone = missed
        if bias == "BULLISH" and price < ef and (ef - price) / ef * 100 > threshold_pct:
            missed = True
        elif bias == "BEARISH" and price > et and (price - et) / et * 100 > threshold_pct:
            missed = True

    approach_pct = 0.08   # within 0.08% of entry edge → approaching
    approaching  = not in_entry and dist_pct <= approach_pct and not missed

    if sl_hit:
        action = "SL_HIT"
    elif tp3_hit:
        action = "TP3_HIT"
    elif tp2_hit:
        action = "TP2_HIT"
    elif tp1_hit:
        action = "TP1_HIT"
    elif in_entry and status == "PENDING":
        action = "ENTER"
    elif missed:
        action = "MISSED"
    elif approaching:
        action = "APPROACHING"
    else:
        action = "WAIT"

    return {
        "symbol":          setup.get("symbol"),
        "setup_id":        setup.get("id"),
        "bias":            bias,
        "current_price":   price,
        "in_entry_zone":   in_entry,
        "distance_percent": dist_pct,
        "sl_hit":          sl_hit,
        "tp1_hit":         tp1_hit,
        "tp2_hit":         tp2_hit,
        "tp3_hit":         tp3_hit,
        "missed":          missed,
        "approaching":     approaching,
        "action":          action,
    }


# ── Gemini visual analysis ────────────────────────────────────────────────────

def _gemini_visual_check(symbol: str, setup: dict, price: float, config: dict) -> str:
    """
    Take a TradingView screenshot and ask Gemini if the setup is still valid.
    Returns: VALID | INVALID | MODIFY_SL:<new_sl> | ERROR
    """
    screenshot_path = f"/tmp/chart_{symbol}_{int(time.time())}.png"

    # Take screenshot via TradingView MCP
    try:
        from tools.tradingview_client import MCPClient
        client = MCPClient()
        if client.connect():
            client.call_tool("chart_get_state", {}, timeout=8)
            time.sleep(0.5)
            result = client.call_tool("capture_screenshot", {
                "region": "chart",
                "filename": f"chart_{symbol}",
            })
            client.disconnect()
            # result may include a file path
            saved_path = result.get("path") or result.get("file") if result else None
            if saved_path and os.path.exists(saved_path):
                screenshot_path = saved_path
    except Exception as e:
        print(f"[Gemini] Screenshot failed: {e}", file=sys.stderr)

    entry = setup.get("entry_zone", {})
    sl    = setup.get("stop_loss")
    tps   = [t["level"] if isinstance(t, dict) else t for t in setup.get("take_profits", [])]

    prompt = (
        f"You are monitoring a live SMC trade setup for {symbol}.\n\n"
        f"Setup: {setup.get('bias')} | Entry: {entry.get('from')}-{entry.get('to')} | "
        f"SL: {sl} | TPs: {tps}\n"
        f"Current price: {price}\n"
        f"Invalidation condition: {setup.get('invalidation', 'N/A')}\n\n"
        f"Analyze the current price action. Is this setup still valid?\n\n"
        f"Answer in EXACTLY this format (one line):\n"
        f"VALID — <one sentence reason>\n"
        f"or\n"
        f"INVALID — <one sentence reason>\n"
        f"or\n"
        f"MODIFY_SL:<new_sl_price> — <one sentence reason>"
    )

    gemini_cmd = config.get("gemini", {}).get("cli_command", "gemini")
    model      = config.get("gemini", {}).get("model", "gemini-2.5-flash")

    cmd = [gemini_cmd, "--model", model, "-p", prompt]
    if os.path.exists(screenshot_path):
        # Attempt to pass screenshot — Gemini CLI image syntax varies by version
        cmd = [gemini_cmd, "--model", model, "--image", screenshot_path, "-p", prompt]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                env={**os.environ, "TERM": "dumb"})
        response = result.stdout.strip()
        if result.returncode != 0 or not response:
            # Fallback: try without image
            result2 = subprocess.run(
                [gemini_cmd, "--model", model, "-p", prompt],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "TERM": "dumb"}
            )
            response = result2.stdout.strip() or "ERROR"
        return response.split("\n")[0].strip()   # first line only
    except FileNotFoundError:
        return "ERROR — gemini CLI not found"
    except subprocess.TimeoutExpired:
        return "ERROR — timeout"
    except Exception as e:
        return f"ERROR — {e}"


# ── Claude confirmation ───────────────────────────────────────────────────────

def _claude_confirm(symbol: str, setup: dict, gemini_verdict: str, price: float) -> str:
    """
    Ask Claude to confirm Gemini's recommendation.
    Returns: APPROVED | REJECTED | MODIFY_SL:<price>
    """
    prompt = (
        f"Gemini has flagged setup {setup.get('id')} for {symbol}.\n\n"
        f"Setup: {setup.get('bias')} | Entry: {setup.get('entry_zone')} | "
        f"SL: {setup.get('stop_loss')} | R:R: {setup.get('risk_reward')}\n"
        f"Current price: {price}\n"
        f"Gemini verdict: {gemini_verdict}\n\n"
        f"Do you approve this action?\n"
        f"Reply in EXACTLY this format:\n"
        f"APPROVED — <reason>\n"
        f"or\n"
        f"REJECTED — <reason>\n"
        f"or\n"
        f"MODIFY_SL:<new_sl> — <reason>"
    )
    try:
        result = subprocess.run(
            ["claude", "-p", prompt],
            capture_output=True, text=True, timeout=90
        )
        response = result.stdout.strip()
        return response.split("\n")[0].strip() if response else "REJECTED — no response"
    except Exception as e:
        return f"REJECTED — claude error: {e}"


# ── Event handlers ────────────────────────────────────────────────────────────

def _handle_tp1(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    entry  = setup.get("entry_zone", {})
    be     = (entry.get("from", 0) + entry.get("to", 0)) / 2   # midpoint of entry = breakeven

    print(f"  ✅ [{symbol}] TP1 HIT at {price} — moving SL to breakeven {be:.5f}")
    setup["tp1_hit"]       = True
    setup["breakeven_price"] = round(be, 5)
    setup["stop_loss"]     = round(be, 5)
    setup["status"]        = "TP1_HIT"
    setup["tp1_price"]     = price
    setup["tp1_time"]      = _now_iso()

    _notify("tp1_hit", f"TP1 reached at {price}. SL moved to breakeven {be:.5f}.", symbol=symbol)
    _notify("sl_to_breakeven", f"SL moved to {be:.5f} (entry midpoint). Trade now risk-free.", symbol=symbol)

def _handle_tp2(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    tps    = setup.get("take_profits", [])
    tp1_level = (tps[0]["level"] if isinstance(tps[0], dict) else tps[0]) if tps else setup["stop_loss"]

    print(f"  ✅ [{symbol}] TP2 HIT at {price} — moving SL to TP1 {tp1_level}")
    setup["tp2_hit"]   = True
    setup["stop_loss"] = round(tp1_level, 5)
    setup["status"]    = "TP2_HIT"
    setup["tp2_price"] = price
    setup["tp2_time"]  = _now_iso()

    _notify("tp2_hit", f"TP2 reached at {price}. SL locked at TP1 ({tp1_level}).", symbol=symbol)

def _handle_tp3(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    print(f"  🏆 [{symbol}] TP3 HIT at {price} — full target reached!")
    setup["tp3_hit"]   = True
    setup["status"]    = "TP3_HIT"
    setup["tp3_price"] = price
    setup["tp3_time"]  = _now_iso()
    setup["closed_at"] = _now_iso()

    _notify("tp3_hit", f"Full target hit at {price}! Trade closed.", symbol=symbol)

def _handle_sl(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    print(f"  ❌ [{symbol}] SL HIT at {price}")
    setup["status"]    = "SL_HIT"
    setup["closed_at"] = _now_iso()
    setup["sl_price"]  = price

    _notify("sl_hit", f"Stop loss triggered at {price}.", symbol=symbol)

def _handle_entry(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    print(f"  🎯 [{symbol}] PRICE IN ENTRY ZONE at {price}!")
    setup["status"]       = "ACTIVE"
    setup["entry_time"]   = _now_iso()
    setup["entry_actual"] = price

    _notify("entry_triggered", f"Price {price} is in entry zone! Watching for confirmation.", symbol=symbol)

def _handle_missed(setup: dict, setups: list, price: float):
    symbol = setup["symbol"]
    entry  = setup.get("entry_zone", {})
    print(f"  ⚠️  [{symbol}] ENTRY MISSED — price {price} moved past entry zone {entry}")
    setup["status"]    = "MISSED"
    setup["closed_at"] = _now_iso()

    _notify("missed_entry", f"Entry missed. Price {price} moved away from entry zone {entry.get('from')}-{entry.get('to')}.", symbol=symbol)

def _handle_approaching(setup: dict, setups: list, price: float, config: dict):
    symbol = setup["symbol"]
    dist   = setup.get("_dist_pct", "?")
    print(f"  👀 [{symbol}] APPROACHING entry — price {price} (dist {dist}%)")

    _notify("setup_approaching", f"Price {price} approaching entry zone. Running visual check...", symbol=symbol)

    # Gemini visual analysis
    gemini_verdict = _gemini_visual_check(symbol, setup, price, config)
    print(f"  [Gemini] Verdict: {gemini_verdict}")

    if gemini_verdict.startswith("ERROR"):
        # Gemini unavailable — fall back to Claude re-validation
        entry  = setup.get("entry_zone", {})
        prompt = (
            f"Re-validate trade setup {setup.get('id')} for {symbol}. "
            f"Current price: {price}. Entry: {entry.get('from')}-{entry.get('to')}. "
            f"SL: {setup.get('stop_loss')}. Bias: {setup.get('bias')}. "
            f"Invalidation: {setup.get('invalidation')}. "
            f"Is this setup still valid? Reply: VALID or INVALID — one sentence."
        )
        try:
            r = subprocess.run(["claude", "-p", prompt], capture_output=True, text=True, timeout=60)
            response = r.stdout.strip()
            print(f"  [Claude fallback] {response[:120]}")
            if "INVALID" in response.upper():
                setup["status"] = "INVALIDATED"
                setup["closed_at"] = _now_iso()
                _notify("invalidated", f"Claude: {response[:100]}", symbol=symbol)
            else:
                _notify("revalidation", f"Setup confirmed valid. {response[:100]}", symbol=symbol)
        except Exception as e:
            print(f"  [Claude] Error: {e}", file=sys.stderr)
        return

    first_word = gemini_verdict.upper().split("—")[0].strip()

    if first_word == "INVALID" or first_word.startswith("INVALID"):
        # Ask Claude to confirm invalidation
        claude_response = _claude_confirm(symbol, setup, gemini_verdict, price)
        print(f"  [Claude] Confirmation: {claude_response}")
        _notify("gemini_flag", f"Gemini: {gemini_verdict[:80]} | Claude: {claude_response[:60]}", symbol=symbol)

        if claude_response.upper().startswith("APPROVED"):
            setup["status"]    = "INVALIDATED"
            setup["closed_at"] = _now_iso()
            _notify("invalidated", f"Invalidated after Gemini+Claude review. {gemini_verdict[:80]}", symbol=symbol)

    elif first_word.startswith("MODIFY_SL"):
        # Extract new SL and ask Claude
        try:
            new_sl = float(first_word.split(":")[1].strip())
            claude_response = _claude_confirm(symbol, setup, gemini_verdict, price)
            print(f"  [Claude] Confirmation: {claude_response}")
            _notify("gemini_flag", f"Gemini wants SL → {new_sl}. Claude: {claude_response[:60]}", symbol=symbol)

            if claude_response.upper().startswith("APPROVED"):
                setup["stop_loss"] = new_sl
                _notify("sl_to_breakeven", f"SL modified to {new_sl} after Gemini+Claude approval.", symbol=symbol)
            elif claude_response.upper().startswith("MODIFY_SL"):
                override_sl = float(claude_response.split(":")[1].split("—")[0].strip())
                setup["stop_loss"] = override_sl
                _notify("sl_to_breakeven", f"SL set to {override_sl} (Claude override).", symbol=symbol)
        except (ValueError, IndexError):
            pass
    else:
        # VALID — just notify confirmation
        _notify("revalidation", f"Gemini: {gemini_verdict[:100]}", symbol=symbol)


# ── Main cycle ────────────────────────────────────────────────────────────────

def run_cycle(heartbeat: bool = True) -> dict:
    config = _load_config()
    setups = _load_setups()
    active = [s for s in setups if s.get("status") in ("PENDING", "ACTIVE", "TP1_HIT", "TP2_HIT")]

    print(f"\n[Monitor] {_now_iso()} — {len(active)} active setup(s)")
    summary = {"checked": 0, "events": [], "errors": []}

    for setup in active:
        symbol = setup.get("symbol", "?")
        price  = _get_price(symbol)
        if price == 0.0:
            print(f"  [{symbol}] ⚠️  Price unavailable — skipping")
            summary["errors"].append(symbol)
            continue

        report = _check(setup, price)
        setup["_dist_pct"] = report["distance_percent"]   # temp field for handler
        action = report["action"]
        summary["checked"] += 1

        print(f"  [{symbol}] {price} | Action: {action} | Dist: {report['distance_percent']}%")

        if   action == "SL_HIT":     _handle_sl(setup, setups, price)
        elif action == "TP3_HIT":    _handle_tp3(setup, setups, price)
        elif action == "TP2_HIT":    _handle_tp2(setup, setups, price)
        elif action == "TP1_HIT":    _handle_tp1(setup, setups, price)
        elif action == "ENTER":      _handle_entry(setup, setups, price)
        elif action == "MISSED":     _handle_missed(setup, setups, price)
        elif action == "APPROACHING":_handle_approaching(setup, setups, price, config)

        if action != "WAIT":
            summary["events"].append(f"{symbol}:{action}")

        # Clean up temp field
        setup.pop("_dist_pct", None)

    _save_setups(setups)

    # Heartbeat notification
    if heartbeat:
        closed = len([s for s in setups if s.get("status") not in ("PENDING", "ACTIVE", "TP1_HIT", "TP2_HIT")])
        msg = (
            f"Agent alive | Active: {len(active)} | Checked: {summary['checked']} | "
            f"Closed: {closed} | Events: {summary['events'] or 'none'}"
        )
        _notify("heartbeat", msg)
        print(f"[Monitor] Heartbeat sent.")

    print(f"[Monitor] Cycle done. Events: {summary['events'] or 'none'}")
    return summary


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="SMC Monitor Agent — one cycle")
    parser.add_argument("--no-heartbeat", action="store_true", help="Skip heartbeat notification")
    args = parser.parse_args()
    result = run_cycle(heartbeat=not args.no_heartbeat)
    print(json.dumps(result, indent=2))
