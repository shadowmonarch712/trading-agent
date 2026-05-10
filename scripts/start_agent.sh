#!/usr/bin/env bash
# start_agent.sh — Full agent startup: analysis + continuous monitoring.
#
# Usage:
#   bash scripts/start_agent.sh              # Start full agent
#   bash scripts/start_agent.sh --analysis-only   # Single scan, no monitor
#   bash scripts/start_agent.sh --monitor-only    # Start monitor only (no initial scan)
#   bash scripts/start_agent.sh --interactive     # Interactive Claude session

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

# ─── Dependency checks ─────────────────────────────────────────────────────────
check_deps() {
    echo "Checking dependencies..."
    local missing=()

    command -v python3 &>/dev/null || command -v python3 &>/dev/null || missing+=("python3")
    command -v claude &>/dev/null || missing+=("claude (Claude Code CLI)")
    # chart_drawer.py draws directly via TradingView MCP — no Gemini required

    # Python packages
    python3 -c "import numpy, pandas" 2>/dev/null || echo "  ⚠️  numpy/pandas not installed — run: pip install numpy pandas"

    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "❌ Missing required tools: ${missing[*]}"
        echo "   Install Claude Code: https://claude.ai/code"
        exit 1
    fi
    echo "  ✅ Core dependencies OK"
}

print_banner() {
    echo ""
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║                                                              ║"
    echo "║           SMC-Alpha Trading Agent v1.0.0                    ║"
    echo "║      Smart Money Concepts + Traditional Analysis             ║"
    echo "║                                                              ║"
    echo "╠══════════════════════════════════════════════════════════════╣"
    echo "║  Architecture:                                               ║"
    echo "║    Claude  → Planner / Analyst / Decision-Maker             ║"
    echo "║    Gemini  → Chart Visualizer / Setup Monitor               ║"
    echo "║    TV MCP  → Live Market Data Source                        ║"
    echo "║    ntfy    → Push Notification System                       ║"
    echo "╚══════════════════════════════════════════════════════════════╝"
    echo ""
    echo "  Started: $(date -u +"%Y-%m-%d %H:%M:%S UTC")"
    echo ""
}

# ─── Mode selection ────────────────────────────────────────────────────────────
MODE="${1:-full}"

print_banner
check_deps

case "$MODE" in

    --interactive | interactive)
        echo "Starting interactive Claude session..."
        echo "Claude will load CLAUDE.md and trade memory automatically."
        echo ""
        exec claude
        ;;

    --analysis-only | analysis)
        echo "Running single market analysis..."
        bash "$SCRIPT_DIR/run_analysis.sh"
        ;;

    --monitor-only | monitor)
        echo "Starting monitor daemon (skipping initial scan)..."
        bash "$SCRIPT_DIR/monitor_loop.sh" --daemon
        echo ""
        echo "Monitor running in background. To stop: bash scripts/monitor_loop.sh --stop"
        echo "Logs: $LOG_DIR/monitor.log"
        ;;

    *)
        # Full agent: analysis + monitor
        echo "Mode: Full Agent (analysis + monitoring)"
        echo ""

        # Initial market scan
        echo "Step 1/2 — Running initial market analysis..."
        bash "$SCRIPT_DIR/run_analysis.sh" || echo "⚠️  Analysis encountered errors, continuing..."

        echo ""
        echo "Step 2/2 — Starting continuous monitor (every 5 min)..."
        bash "$SCRIPT_DIR/monitor_loop.sh" --daemon

        echo ""
        echo "╔══════════════════════════════════════╗"
        echo "║       SMC Agent Running              ║"
        echo "╠══════════════════════════════════════╣"
        echo "║  Monitor PID: $(cat "$LOG_DIR/monitor.pid" 2>/dev/null || echo '?')              ║"
        echo "║  Monitor Log: logs/monitor.log       ║"
        echo "║  Interval   : 5 minutes              ║"
        echo "╠══════════════════════════════════════╣"
        echo "║  Commands:                           ║"
        echo "║  • View log : tail -f logs/monitor.log║"
        echo "║  • Stop     : bash scripts/monitor_loop.sh --stop   ║"
        echo "║  • Re-scan  : bash scripts/run_analysis.sh           ║"
        echo "║  • Analysis : claude (interactive)  ║"
        echo "╚══════════════════════════════════════╝"
        ;;
esac
