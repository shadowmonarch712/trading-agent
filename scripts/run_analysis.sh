#!/usr/bin/env bash
# run_analysis.sh — Run a full SMC market scan and generate trade setups.
# Usage:
#   bash scripts/run_analysis.sh              # Scan session-appropriate pairs
#   bash scripts/run_analysis.sh EURUSD       # Analyze a specific symbol
#   bash scripts/run_analysis.sh --all        # Scan all configured pairs

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"
TIMESTAMP=$(date -u +"%Y%m%d_%H%M%S")
LOG_FILE="$LOG_DIR/analysis_$TIMESTAMP.log"

mkdir -p "$LOG_DIR"

log() { echo "[$(date -u +"%H:%M:%S UTC")] $*" | tee -a "$LOG_FILE"; }

# ─── Banner ────────────────────────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════════════════╗"
echo "║         SMC Trading Agent — Market Analysis              ║"
echo "║              $(date -u +"%Y-%m-%d %H:%M UTC")                    ║"
echo "╚══════════════════════════════════════════════════════════╝"
echo ""

# ─── Determine pairs to scan ───────────────────────────────────────────────────
cd "$PROJECT_DIR"

if [[ "${1:-}" == "--all" ]]; then
    log "Mode: Scanning ALL configured pairs"
    PAIRS=$(python3 tools/market_scanner.py --pairs-only)
elif [[ -n "${1:-}" ]] && [[ "${1:-}" != "--"* ]]; then
    log "Mode: Single symbol analysis — $1"
    PAIRS="$1"
else
    log "Mode: Session-based scan"
    PAIRS=$(python3 tools/market_scanner.py --pairs-only)
fi

log "Pairs to analyze: $PAIRS"
log "Log file: $LOG_FILE"

# ─── Check active setup count ──────────────────────────────────────────────────
MAX_SETUPS=$(python3 -c "import json; c=json.load(open('config.json')); print(c['analysis']['max_active_setups'])")
ACTIVE_COUNT=$(python3 -c "
import json, os
f = 'memory/active_setups.json'
if os.path.exists(f):
    d = json.load(open(f))
    print(len([s for s in d.get('setups',[]) if s.get('status') in ('PENDING','ACTIVE')]))
else:
    print(0)
")

log "Active setups: $ACTIVE_COUNT / $MAX_SETUPS"

if [[ "$ACTIVE_COUNT" -gt 0 ]]; then
    log "Active setups: $ACTIVE_COUNT — continuing scan for additional setups."
fi

# ─── Review memory before analysis ────────────────────────────────────────────
log "Reading trade memory..."
RECENT_LEARNINGS=$(python3 -c "
import json
mem = json.load(open('.claude/trade_memory.json'))
learnings = mem.get('recent_learnings', [])[:3]
stats = mem.get('statistics', {})
print(f\"Win rate: {stats.get('win_rate', 0)}% | Best session: {stats.get('best_performing_session', 'N/A')}\")
for l in learnings:
    print(f\"  [{l.get('date','')}] {l.get('symbol','')}: {l.get('learning','')}\")
" 2>/dev/null || echo "No previous trades")
log "Memory: $RECENT_LEARNINGS"

# ─── Fetch data and analyze each pair ──────────────────────────────────────────
SETUPS_FOUND=0

for SYMBOL in $PAIRS; do
    log "─── Analyzing $SYMBOL ───"

    # Fetch all timeframes
    DATA_FILE="/tmp/smc_data_${SYMBOL}_${TIMESTAMP}.json"
    log "  Fetching data for $SYMBOL..."
    python3 tools/tradingview_client.py \
        --symbol "$SYMBOL" \
        --all-timeframes \
        --bars 300 \
        --output "$DATA_FILE" 2>> "$LOG_FILE" || {
        log "  ❌ Failed to fetch data for $SYMBOL"
        continue
    }

    # Run SMC analysis — always dump structure for Gemini visualization
    STRUCTURE_FILE="/tmp/smc_structure_${SYMBOL}_${TIMESTAMP}.json"
    log "  Running SMC analysis..."
    SETUP_JSON=$(python3 tools/smc_analyzer.py \
        --symbol "$SYMBOL" \
        --data-file "$DATA_FILE" \
        --save \
        --dump-structure "$STRUCTURE_FILE" 2>> "$LOG_FILE") || {
        log "  ⛔ No valid setup for $SYMBOL"
        rm -f "$DATA_FILE"
        continue
    }

    if echo "$SETUP_JSON" | grep -q '"status": "PENDING"'; then
        SETUPS_FOUND=$((SETUPS_FOUND + 1))
        ACTIVE_COUNT=$((ACTIVE_COUNT + 1))
        log "  ✅ Setup found for $SYMBOL!"

        # Send notification
        python3 tools/notify.py --type new_setup \
            --symbol "$SYMBOL" \
            --message "$(echo "$SETUP_JSON" | python3 -c "
import json,sys
s=json.load(sys.stdin)
print(f\"{s.get('bias','?')} | Entry: {s.get('entry_zone',{}).get('from','?')}-{s.get('entry_zone',{}).get('to','?')} | SL: {s.get('stop_loss','?')} | R:R: {s.get('risk_reward','?')} | Score: {s.get('score','?')}/10\")
" 2>/dev/null || echo "New setup detected")" 2>> "$LOG_FILE" || true

        # Draw setup directly on TradingView chart
        log "  Drawing setup on chart..."
        python3 tools/chart_drawer.py \
            --draw-setup \
            --symbol "$SYMBOL" 2>> "$LOG_FILE" || log "  ⚠️ Chart draw skipped"
    else
        log "  ⛔ No valid setup for $SYMBOL — drawing structure on chart..."

        # Draw structure analysis even when no setup qualifies
        if [[ -f "$STRUCTURE_FILE" ]]; then
            python3 tools/chart_drawer.py \
                --draw-structure \
                --structure-file "$STRUCTURE_FILE" \
                --symbol "$SYMBOL" 2>> "$LOG_FILE" || log "  ⚠️ Structure draw skipped"
        fi
    fi

    rm -f "$DATA_FILE" "$STRUCTURE_FILE"
done

# ─── Summary ───────────────────────────────────────────────────────────────────
echo ""
log "═══ Analysis Complete ═══"
log "Pairs scanned: $(echo "$PAIRS" | wc -w)"
log "New setups found: $SETUPS_FOUND"
log "Total active setups: $ACTIVE_COUNT"

# Send status update
python3 tools/notify.py --type scan_complete \
    --message "Scan complete. $SETUPS_FOUND new setup(s) found. Total active: $ACTIVE_COUNT." 2>/dev/null || true

echo ""
log "Full log: $LOG_FILE"
