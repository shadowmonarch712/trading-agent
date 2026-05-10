"""
Market Scanner — Session-based pair selection and active setup status.
"""

import json
import argparse
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"


def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)


def get_current_session(utc_hour: int, config: dict) -> list[str]:
    """Return active sessions for a given UTC hour."""
    sessions = []
    s = config["sessions"]

    def in_session(start: str, end: str) -> bool:
        sh, sm = map(int, start.split(":"))
        eh, em = map(int, end.split(":"))
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        current_min = utc_hour * 60
        return start_min <= current_min < end_min

    if in_session(s["tokyo"]["start_utc"], s["tokyo"]["end_utc"]):
        sessions.append("Tokyo")
    if in_session(s["london"]["start_utc"], s["london"]["end_utc"]):
        sessions.append("London")
    if in_session(s["new_york"]["start_utc"], s["new_york"]["end_utc"]):
        sessions.append("New_York")
    if in_session(s["overlap"]["start_utc"], s["overlap"]["end_utc"]):
        sessions.append("Overlap")

    return sessions if sessions else ["Off_Hours"]


def get_pairs_for_session(sessions: list[str], config: dict) -> list[str]:
    """Return deduplicated pair list for active sessions, capped by per-session limits."""
    forex = config["markets"]["forex"]
    crypto = config["markets"]["crypto"]
    analysis = config["analysis"]

    # Count distinct trading sessions (exclude the derived "Overlap" tag)
    base_sessions = [s for s in sessions if s not in ("Overlap", "Off_Hours")]
    session_count = len(base_sessions)

    # Pick the cap: single session → 5, two or more sessions → 10
    if session_count >= 2:
        forex_cap = analysis.get("max_pairs_per_session_overlap", 10)
    else:
        forex_cap = analysis.get("max_pairs_per_session", 5)

    pairs = []
    if "Overlap" in sessions:
        pairs.extend(forex["overlap_pairs"])
    else:
        for session in sessions:
            key = session.lower().replace("_", "") + "_pairs"
            if key in forex:
                pairs.extend(forex[key])

    if not pairs:
        pairs = forex["london_pairs"]  # default fallback

    # Deduplicate while preserving priority order, then cap
    seen = set()
    unique_pairs = [p for p in pairs if not (p in seen or seen.add(p))]
    unique_pairs = unique_pairs[:forex_cap]

    if config["markets"]["crypto"]["enabled"]:
        unique_pairs.extend(crypto["watchlist"])

    return unique_pairs


def get_active_setups() -> list[dict]:
    if not ACTIVE_SETUPS_FILE.exists():
        return []
    with open(ACTIVE_SETUPS_FILE) as f:
        data = json.load(f)
    return data.get("setups", [])


def print_status(config: dict):
    now = datetime.now(timezone.utc)
    sessions = get_current_session(now.hour, config)
    pairs = get_pairs_for_session(sessions, config)
    active = get_active_setups()

    print(f"\n{'='*50}")
    print(f"  SMC Trading Agent — Market Scanner")
    print(f"{'='*50}")
    print(f"  UTC Time   : {now.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Session(s) : {', '.join(sessions)}")
    print(f"  Scan Pairs : {', '.join(pairs)}")
    print(f"  Active Setups: {len(active)}/{config['analysis']['max_active_setups']}")

    if active:
        print(f"\n  Active Setups:")
        for s in active:
            print(f"    [{s.get('status','?')}] {s.get('symbol','?')} — {s.get('bias','?')} | Score: {s.get('score','?')}")
    print(f"{'='*50}\n")

    return {"sessions": sessions, "pairs": pairs, "active_setups": active}


def main():
    parser = argparse.ArgumentParser(description="Market Scanner")
    parser.add_argument("--status", action="store_true", help="Print full status")
    parser.add_argument("--pairs-only", action="store_true", help="Print pairs list only")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    config = load_config()
    now = datetime.now(timezone.utc)
    sessions = get_current_session(now.hour, config)
    pairs = get_pairs_for_session(sessions, config)
    active = get_active_setups()

    if args.json:
        print(json.dumps({
            "sessions": sessions,
            "pairs": pairs,
            "active_setups_count": len(active),
            "active_setups": active,
            "utc_time": now.isoformat()
        }, indent=2))
    elif args.pairs_only:
        print(" ".join(pairs))
    else:
        print_status(config)


if __name__ == "__main__":
    main()
