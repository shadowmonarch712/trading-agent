"""
ntfy Notification System — Push alerts for trade events.

Sends notifications to ntfy.sh (or self-hosted instance) for all trade events.
Topics: trading-agent-critical, trading-agent-setup, trading-agent-status
"""

import json
import argparse
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
CONFIG_FILE = BASE_DIR / "config.json"

NOTIFICATION_TYPES = {
    "new_setup":       {"topic": "setup",    "priority": "high",   "tags": ["chart_with_upwards_trend"], "title": "New Trade Setup"},
    "entry_triggered": {"topic": "critical", "priority": "urgent", "tags": ["white_check_mark"],         "title": "Entry Triggered"},
    "sl_hit":          {"topic": "critical", "priority": "urgent", "tags": ["x"],                        "title": "Stop Loss Hit"},
    "tp_hit":          {"topic": "critical", "priority": "high",   "tags": ["moneybag"],                 "title": "Take Profit Hit"},
    "tp1_hit":         {"topic": "critical", "priority": "high",   "tags": ["moneybag"],                 "title": "TP1 Hit"},
    "tp2_hit":         {"topic": "critical", "priority": "high",   "tags": ["moneybag"],                 "title": "TP2 Hit"},
    "tp3_hit":         {"topic": "critical", "priority": "high",   "tags": ["trophy"],                   "title": "TP3 Hit — Full Target!"},
    "invalidated":     {"topic": "setup",    "priority": "default","tags": ["warning"],                  "title": "Setup Invalidated"},
    "status_update":   {"topic": "status",   "priority": "low",    "tags": ["robot"],                    "title": "Agent Status Update"},
    "setup_approaching": {"topic": "setup",  "priority": "high",   "tags": ["eyes"],                    "title": "Price Approaching Entry"},
    "revalidation":    {"topic": "setup",    "priority": "high",   "tags": ["magnifying_glass_tilted_right"], "title": "Setup Re-validated"},
    "scan_complete":   {"topic": "status",   "priority": "low",    "tags": ["satellite"],                "title": "Market Scan Complete"},
    "agent_start":     {"topic": "status",   "priority": "default","tags": ["rocket"],                   "title": "SMC Agent Started"},
    "agent_stop":      {"topic": "status",   "priority": "default","tags": ["stop_sign"],                "title": "SMC Agent Stopped"},
    "heartbeat":       {"topic": "status",   "priority": "min",    "tags": ["green_heart"],              "title": "Agent Heartbeat"},
    "sl_to_breakeven": {"topic": "critical", "priority": "high",   "tags": ["shield"],                   "title": "SL Moved to Breakeven"},
    "missed_entry":    {"topic": "setup",    "priority": "default","tags": ["no_entry"],                 "title": "Entry Missed"},
    "gemini_flag":     {"topic": "setup",    "priority": "high",   "tags": ["magnifying_glass_tilted_left"], "title": "Gemini Setup Alert"},
}


def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        return json.load(f)


def send_notification(
    notification_type: str,
    message: str,
    symbol: str = "",
    extra_data: dict = None,
    config: dict = None
) -> bool:
    """
    Send a push notification via ntfy.

    Args:
        notification_type: Key from NOTIFICATION_TYPES
        message: Notification body
        symbol: Trading symbol (appended to title if provided)
        extra_data: Additional data to include in message
        config: Pre-loaded config dict (loads from file if None)

    Returns:
        True if successful, False otherwise
    """
    if config is None:
        config = load_config()

    if not config["notifications"]["enabled"]:
        print(f"[ntfy] Notifications disabled. Message: {message}")
        return True

    notif = NOTIFICATION_TYPES.get(notification_type, NOTIFICATION_TYPES["status_update"])
    server = config["notifications"]["ntfy_server"]

    # Select topic
    topic_key = f"ntfy_topic_{notif['topic']}"
    topic = config["notifications"].get(topic_key, "trading-agent-status")

    # Build title
    title = notif["title"]
    if symbol:
        title = f"{title} - {symbol}"

    # Build full message
    full_message = message
    if extra_data:
        full_message += f"\n\n{json.dumps(extra_data, indent=2)}"

    # Add timestamp
    ts = datetime.now(timezone.utc).strftime("%H:%M UTC")
    full_message += f"\n[{ts}]"

    # Build ntfy URL
    url = f"{server}/{topic}"

    # Prepare headers
    headers = {
        "Title": title,
        "Priority": notif["priority"],
        "Tags": ",".join(notif["tags"]),
        "Content-Type": "text/plain; charset=utf-8"
    }

    # Add click action for trading symbols
    if symbol:
        headers["Click"] = f"https://www.tradingview.com/chart/?symbol={symbol}"
        headers["Actions"] = f"view, Chart, https://www.tradingview.com/chart/?symbol={symbol}"

    try:
        data = full_message.encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                print(f"[ntfy] ✅ Sent: [{notification_type}] {title} — {message[:60]}")
                return True
            else:
                print(f"[ntfy] ❌ HTTP {resp.status}: {resp.read().decode()}")
                return False
    except Exception as e:
        print(f"[ntfy] ❌ Failed to send notification: {e}")
        return False


def send_setup_alert(setup: dict, config: dict = None):
    """Send a formatted new trade setup notification."""
    if config is None:
        config = load_config()

    symbol = setup.get("symbol", "?")
    bias = setup.get("bias", "?")
    entry = setup.get("entry_zone", {})
    sl = setup.get("stop_loss", "?")
    tps = setup.get("take_profits", [])
    score = setup.get("score", "?")
    rr = setup.get("risk_reward", "?")
    confluence = setup.get("confluence", [])

    tp_str = " | ".join(f"TP{i+1}: {tp['level']}" for i, tp in enumerate(tps[:3]))

    message = (
        f"{bias} Setup\n"
        f"Entry: {entry.get('from', '?')} – {entry.get('to', '?')}\n"
        f"SL: {sl}\n"
        f"{tp_str}\n"
        f"R:R: {rr}:1 | Score: {score}/10\n"
        f"Confluence: {', '.join(confluence[:3])}"
    )

    send_notification("new_setup", message, symbol=symbol, config=config)


def send_status_update(active_setups: list[dict], config: dict = None):
    """Send a periodic status update with all active setups."""
    if config is None:
        config = load_config()

    if not active_setups:
        message = "No active setups. Scanning markets..."
    else:
        lines = [f"Active Setups: {len(active_setups)}"]
        for s in active_setups:
            entry = s.get("entry_zone", {})
            lines.append(
                f"• {s.get('symbol','?')} [{s.get('bias','?')}] "
                f"Entry: {entry.get('from','?')}–{entry.get('to','?')} "
                f"[{s.get('status','?')}]"
            )
        message = "\n".join(lines)

    send_notification("status_update", message, config=config)


def main():
    parser = argparse.ArgumentParser(description="ntfy Notification System")
    parser.add_argument("--type", required=True, choices=list(NOTIFICATION_TYPES.keys()),
                        help="Notification type")
    parser.add_argument("--message", required=True, help="Notification message")
    parser.add_argument("--symbol", default="", help="Trading symbol")
    parser.add_argument("--test", action="store_true", help="Send a test notification")
    args = parser.parse_args()

    config = load_config()

    if args.test:
        success = send_notification(
            "agent_start",
            "SMC Trading Agent is online. Monitoring Forex + Crypto markets.",
            config=config
        )
        sys.exit(0 if success else 1)

    success = send_notification(args.type, args.message, symbol=args.symbol, config=config)
    import sys
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    import sys
    main()
