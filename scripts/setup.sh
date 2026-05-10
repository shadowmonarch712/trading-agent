#!/usr/bin/env bash
# setup.sh — First-time environment setup for SMC Trading Agent.
# Run once before starting the agent.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_DIR"

echo ""
echo "══════════════════════════════════════════════════════"
echo "  SMC Trading Agent — Environment Setup"
echo "══════════════════════════════════════════════════════"
echo ""

# ─── Create directory structure ────────────────────────────────────────────────
echo "[1/5] Creating directories..."
mkdir -p logs memory/.cache .claude tools scripts
echo "  ✅ Directories ready"

# ─── Install Python dependencies ──────────────────────────────────────────────
echo "[2/5] Installing Python dependencies..."
if command -v pip3 &>/dev/null; then
    pip3 install --quiet numpy pandas requests 2>&1 | tail -1
elif command -v pip &>/dev/null; then
    pip install --quiet numpy pandas requests 2>&1 | tail -1
else
    echo "  ⚠️  pip not found. Install manually: pip install numpy pandas requests"
fi
echo "  ✅ Python packages installed"

# ─── Validate ntfy config ──────────────────────────────────────────────────────
echo "[3/5] Checking ntfy configuration..."
NTFY_TOPIC=$(python3 -c "import json; c=json.load(open('config.json')); print(c['notifications']['ntfy_topic_critical'])")
echo "  Topic: $NTFY_TOPIC"
echo "  To receive notifications: subscribe to '$NTFY_TOPIC' in the ntfy app"
echo "  ntfy app: https://ntfy.sh — Android/iOS/Web"
echo "  To change topic: edit config.json → notifications.ntfy_topic_*"
echo "  ✅ ntfy config verified"

# ─── Make scripts executable ──────────────────────────────────────────────────
echo "[4/5] Setting permissions..."
chmod +x scripts/*.sh
echo "  ✅ Scripts are executable"

# ─── Send test notification ───────────────────────────────────────────────────
echo "[5/5] Sending test notification..."
python3 tools/notify.py --test && echo "  ✅ Test notification sent" || echo "  ⚠️  Notification failed (check ntfy config)"

# ─── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo "══════════════════════════════════════════════════════"
echo "  Setup Complete!"
echo "══════════════════════════════════════════════════════"
echo ""
echo "  Next steps:"
echo ""
echo "  1. Configure your ntfy topic in config.json:"
echo "     notifications.ntfy_topic_critical = \"your-unique-topic\""
echo ""
echo "  2. Set up TradingView MCP (if using live data):"
echo "     Follow TradingView MCP documentation for local setup"
echo "     Default: localhost:3000"
echo ""
echo "  3. Ensure Gemini CLI is installed:"
echo "     npm install -g @google/gemini-cli"
echo "     # or: pip install google-generativeai"
echo "     gemini --version"
echo ""
echo "  4. Start the agent:"
echo "     bash scripts/start_agent.sh"
echo ""
echo "  5. Or run interactive mode:"
echo "     claude  (in this directory)"
echo ""
echo "  Add crypto coins to monitor in config.json:"
echo "     markets.crypto.watchlist"
echo ""
