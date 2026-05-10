#!/usr/bin/env bash
# monitor_loop.sh — Continuous 5-minute monitoring daemon.
# Checks all active setups, detects price proximity, triggers re-validation.
#
# Usage:
#   bash scripts/monitor_loop.sh              # Run in foreground
#   bash scripts/monitor_loop.sh --daemon     # Run in background (logs to logs/monitor.log)
#   bash scripts/monitor_loop.sh --once       # Single check (no loop)
#   bash scripts/monitor_loop.sh --stop       # Stop background daemon

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"
PID_FILE="$LOG_DIR/monitor.pid"
MONITOR_LOG="$LOG_DIR/monitor.log"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

# ─── Load config ───────────────────────────────────────────────────────────────
INTERVAL=$(python3 -c "import json; c=json.load(open('config.json')); print(c['monitoring']['interval_seconds'])" 2>/dev/null || echo "300")
MAX_SETUPS=$(python3 -c "import json; c=json.load(open('config.json')); print(c['analysis']['max_active_setups'])" 2>/dev/null || echo "3")
APPROACH_THRESHOLD=$(python3 -c "import json; c=json.load(open('config.json')); print(c['monitoring']['approach_threshold_percent'])" 2>/dev/null || echo "0.05")

log() {
    local msg="[$(date -u +"%Y-%m-%d %H:%M:%S UTC")] $*"
    echo "$msg"
    echo "$msg" >> "$MONITOR_LOG"
}

# ─── Daemon mode ───────────────────────────────────────────────────────────────
if [[ "${1:-}" == "--stop" ]]; then
    if [[ -f "$PID_FILE" ]]; then
        PID=$(cat "$PID_FILE")
        if kill -0 "$PID" 2>/dev/null; then
            kill "$PID"
            rm -f "$PID_FILE"
            echo "Monitor daemon stopped (PID $PID)"
        else
            echo "Monitor daemon not running"
            rm -f "$PID_FILE"
        fi
    else
        echo "No PID file found"
    fi
    exit 0
fi

if [[ "${1:-}" == "--daemon" ]]; then
    if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
        echo "Monitor daemon already running (PID $(cat "$PID_FILE"))"
        exit 0
    fi
    echo "Starting monitor daemon (interval: ${INTERVAL}s)..."
    nohup bash "$0" >> "$MONITOR_LOG" 2>&1 &
    echo $! > "$PID_FILE"
    echo "Monitor daemon started (PID $!, log: $MONITOR_LOG)"
    exit 0
fi

ONCE_MODE=false
[[ "${1:-}" == "--once" ]] && ONCE_MODE=true

# ─── Main monitor function ─────────────────────────────────────────────────────
run_monitor_cycle() {
    local cycle_start=$(date -u +"%H:%M:%S UTC")
    log "──────────────────────────────────────────"
    log "Monitor cycle starting at $cycle_start"

    # Count active setups
    SETUP_COUNT=$(python3 -c "
import json, os
f = 'memory/active_setups.json'
if not os.path.exists(f):
    print(0)
else:
    d = json.load(open(f))
    active = [s for s in d.get('setups',[]) if s.get('status') in ('PENDING','ACTIVE','TP1_HIT','TP2_HIT')]
    print(len(active))
" 2>/dev/null || echo "0")

    if [[ "$SETUP_COUNT" -eq "0" ]]; then
        log "No active setups — triggering market scan..."
        bash "$SCRIPT_DIR/run_analysis.sh" >> "$MONITOR_LOG" 2>&1 || true
        # Still send heartbeat after scan
        python3 tools/notify.py --type heartbeat \
            --message "Agent alive | No setups — scan triggered." 2>/dev/null || true
        log "Cycle complete."
        return
    fi

    log "Monitoring $SETUP_COUNT active setup(s)..."

    # ─── Run full monitor agent (TP/SL/approach/Gemini/heartbeat) ──────────────
    python3 tools/monitor_agent.py 2>> "$MONITOR_LOG" || log "⚠️  monitor_agent.py error"

    log "Cycle complete."
}

# ─── Loop ──────────────────────────────────────────────────────────────────────
if $ONCE_MODE; then
    run_monitor_cycle
    exit 0
fi

log "🚀 Monitor daemon started (interval: ${INTERVAL}s, PID: $$)"
python3 tools/notify.py --type agent_start \
    --message "SMC Trading Agent monitor started. Checking setups every ${INTERVAL}s." 2>/dev/null || true

trap 'log "Monitor stopping..."; python3 tools/notify.py --type agent_stop --message "Monitor stopped." 2>/dev/null || true; exit 0' INT TERM

while true; do
    run_monitor_cycle
    log "Sleeping ${INTERVAL}s until next cycle..."
    sleep "$INTERVAL"
done
