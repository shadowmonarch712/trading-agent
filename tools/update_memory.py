"""
Memory Update Utility — Records trade outcomes and updates statistics.

Updates both .claude/trade_memory.json and memory/trades.json.
"""

import json
import argparse
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
MEMORY_FILE = BASE_DIR / ".claude" / "trade_memory.json"
TRADES_FILE = BASE_DIR / "memory" / "trades.json"
ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"
LEARNINGS_FILE = BASE_DIR / "memory" / "learnings.md"


def load_json(path: Path) -> dict:
    with open(path) as f:
        return json.load(f)


def save_json(path: Path, data: dict):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def get_setup_by_id(setup_id: str) -> dict | None:
    """Find a setup in active_setups.json by ID."""
    if not ACTIVE_SETUPS_FILE.exists():
        return None
    data = load_json(ACTIVE_SETUPS_FILE)
    return next((s for s in data.get("setups", []) if s.get("id") == setup_id), None)


def update_active_setup_status(setup_id: str, status: str):
    """Update the status of an active setup."""
    if not ACTIVE_SETUPS_FILE.exists():
        return
    data = load_json(ACTIVE_SETUPS_FILE)
    for s in data["setups"]:
        if s.get("id") == setup_id:
            s["status"] = status
            s["closed_at"] = datetime.now(timezone.utc).isoformat()
            break
    save_json(ACTIVE_SETUPS_FILE, data)


def recalculate_stats(trades: list[dict]) -> dict:
    """Recalculate global statistics from trade history."""
    if not trades:
        return {
            "total_trades": 0, "wins": 0, "losses": 0,
            "win_rate": 0.0, "average_rr_achieved": 0.0,
            "total_pips": 0, "best_performing_session": "",
            "best_performing_setup_type": ""
        }

    wins = [t for t in trades if t.get("outcome") == "WIN"]
    losses = [t for t in trades if t.get("outcome") == "LOSS"]
    win_rate = round(len(wins) / len(trades) * 100, 1) if trades else 0
    avg_rr = round(sum(t.get("rr_achieved", 0) for t in wins) / len(wins), 2) if wins else 0
    total_pips = sum(t.get("pips", 0) for t in trades)

    # Best session
    session_wins = {}
    for t in trades:
        s = t.get("session", "Unknown")
        if s not in session_wins:
            session_wins[s] = {"wins": 0, "total": 0}
        session_wins[s]["total"] += 1
        if t.get("outcome") == "WIN":
            session_wins[s]["wins"] += 1

    best_session = max(session_wins, key=lambda s: session_wins[s]["wins"] / max(session_wins[s]["total"], 1), default="")

    # Best setup type
    type_wins = {}
    for t in trades:
        setup_type = t.get("setup_type", "Unknown")
        if setup_type not in type_wins:
            type_wins[setup_type] = {"wins": 0, "total": 0}
        type_wins[setup_type]["total"] += 1
        if t.get("outcome") == "WIN":
            type_wins[setup_type]["wins"] += 1

    best_type = max(type_wins, key=lambda s: type_wins[s]["wins"] / max(type_wins[s]["total"], 1), default="")

    return {
        "total_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "average_rr_achieved": avg_rr,
        "total_pips": total_pips,
        "best_performing_session": best_session,
        "best_performing_setup_type": best_type
    }


def record_trade_outcome(
    setup_id: str,
    outcome: str,
    entry_price: float,
    exit_price: float,
    tp_hit: str,
    pips: float,
    rr_achieved: float,
    what_worked: str,
    what_failed: str,
    market_conditions: str,
    learning: str,
    session: str = "",
    setup_type: str = ""
):
    """Record a completed trade in memory files."""

    setup = get_setup_by_id(setup_id)

    trade_record = {
        "id": setup_id,
        "symbol": setup.get("symbol", setup_id.split("_")[0]) if setup else setup_id.split("_")[0],
        "bias": setup.get("bias", "UNKNOWN") if setup else "UNKNOWN",
        "session": session or "Unknown",
        "setup_type": setup_type or (setup.get("confluence", ["unknown"])[0] if setup else "unknown"),
        "outcome": outcome.upper(),
        "entry_price": entry_price,
        "exit_price": exit_price,
        "tp_hit": tp_hit,
        "pips": pips,
        "rr_achieved": rr_achieved,
        "confluence": setup.get("confluence", []) if setup else [],
        "score": setup.get("score", 0) if setup else 0,
        "what_worked": what_worked,
        "what_failed": what_failed,
        "market_conditions": market_conditions,
        "learning": learning,
        "closed_at": datetime.now(timezone.utc).isoformat()
    }

    # Update trades.json
    trades_data = load_json(TRADES_FILE) if TRADES_FILE.exists() else {"trades": [], "last_updated": ""}
    trades_data["trades"].append(trade_record)
    trades_data["last_updated"] = datetime.now(timezone.utc).isoformat()
    save_json(TRADES_FILE, trades_data)

    # Update trade_memory.json
    memory = load_json(MEMORY_FILE)
    all_trades = trades_data["trades"]

    # Recalculate stats
    memory["statistics"] = recalculate_stats(all_trades)
    memory["last_updated"] = datetime.now(timezone.utc).isoformat()

    # Update session stats
    if session and session in memory["session_stats"]:
        sess = memory["session_stats"][session]
        sess["trades"] += 1
        if outcome.upper() == "WIN":
            sess["wins"] += 1
        sess["win_rate"] = round(sess["wins"] / sess["trades"] * 100, 1)

    # Update symbol stats
    symbol = trade_record["symbol"]
    if symbol not in memory["symbol_stats"]:
        memory["symbol_stats"][symbol] = {"trades": 0, "wins": 0, "win_rate": 0.0, "recent_losses": 0}

    sym = memory["symbol_stats"][symbol]
    sym["trades"] += 1
    if outcome.upper() == "WIN":
        sym["wins"] += 1
        sym["recent_losses"] = max(0, sym.get("recent_losses", 0) - 1)
    else:
        sym["recent_losses"] = sym.get("recent_losses", 0) + 1
    sym["win_rate"] = round(sym["wins"] / sym["trades"] * 100, 1)

    # Add learning to recent learnings
    if learning:
        memory["recent_learnings"].insert(0, {
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "symbol": symbol,
            "outcome": outcome.upper(),
            "learning": learning
        })
        memory["recent_learnings"] = memory["recent_learnings"][:20]  # keep last 20

    save_json(MEMORY_FILE, memory)

    # Update active setup status
    update_active_setup_status(setup_id, "CLOSED_WIN" if outcome.upper() == "WIN" else "CLOSED_LOSS")

    # Append to learnings.md
    with open(LEARNINGS_FILE, "a") as f:
        f.write(f"\n### {datetime.now(timezone.utc).strftime('%Y-%m-%d')} — {symbol} [{outcome.upper()}]\n")
        f.write(f"- **What worked**: {what_worked}\n")
        f.write(f"- **What failed**: {what_failed}\n")
        f.write(f"- **Key learning**: {learning}\n")
        f.write(f"- **Conditions**: {market_conditions}\n")

    print(f"\n[Memory] ✅ Trade recorded: {setup_id}")
    print(f"  Outcome: {outcome.upper()} | Pips: {pips:+.1f} | R:R: {rr_achieved:.2f}:1")
    print(f"  Win rate ({symbol}): {memory['symbol_stats'][symbol]['win_rate']}%")
    print(f"  Overall win rate: {memory['statistics']['win_rate']}%")

    return trade_record


def main():
    parser = argparse.ArgumentParser(description="Update Trade Memory")
    parser.add_argument("--trade-id", required=True, help="Trade/setup ID")
    parser.add_argument("--outcome", required=True, choices=["win", "loss"], help="Trade outcome")
    parser.add_argument("--entry", type=float, default=0.0, help="Entry price")
    parser.add_argument("--exit", type=float, default=0.0, help="Exit price")
    parser.add_argument("--tp-hit", default="", help="Which TP was hit (TP1/TP2/TP3)")
    parser.add_argument("--pips", type=float, default=0.0, help="Pips gained/lost")
    parser.add_argument("--rr", type=float, default=0.0, help="R:R achieved")
    parser.add_argument("--session", default="", help="Session: Tokyo/London/New_York/Overlap")
    parser.add_argument("--what-worked", default="", help="What went right")
    parser.add_argument("--what-failed", default="", help="What went wrong")
    parser.add_argument("--conditions", default="", help="Market conditions")
    parser.add_argument("--learning", default="", help="Key learning from this trade")
    args = parser.parse_args()

    record_trade_outcome(
        setup_id=args.trade_id,
        outcome=args.outcome,
        entry_price=args.entry,
        exit_price=args.exit,
        tp_hit=args.tp_hit,
        pips=args.pips,
        rr_achieved=args.rr,
        what_worked=args.what_worked,
        what_failed=args.what_failed,
        market_conditions=args.conditions,
        learning=args.learning,
        session=args.session
    )


if __name__ == "__main__":
    main()
