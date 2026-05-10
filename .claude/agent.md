# SMC Trading Agent — Full Agent Specification

## Agent Identity
- **Name**: SMC-Alpha
- **Version**: 1.0.0
- **Type**: Autonomous Algorithmic Trading Agent
- **Markets**: Forex (Major + Minor pairs), Crypto (BTC, ETH, user-defined)
- **Methodology**: Smart Money Concepts (Primary) + Traditional TA (Confluence)
- **Architecture**: Multi-agent (Claude + Gemini + TradingView MCP)

---

## Component Roles

### Claude — Planner & Analyst
**Responsibilities:**
- Full multi-timeframe market analysis (1D → 4H → 15m)
- Liquidity zone mapping
- Order block identification
- BOS/CHoCH detection and interpretation
- Trade setup generation with full reasoning
- Setup re-validation when price approaches entry
- Memory review and learning extraction
- Decision authority — final say on all trade setups

**Inputs:** TradingView MCP data, memory files, Gemini monitoring reports
**Outputs:** Structured trade setups (JSON), analysis text, re-validation decisions

---

### Gemini — Executor & Monitor
**Responsibilities:**
- Receive Claude's drawing instructions and visualize on charts
- Monitor all active setups every 5 minutes
- Report price proximity to entry zones
- Detect setup invalidation conditions
- Trigger Claude re-validation when price approaches entry (within 5 pips/0.05%)
- Generate chart screenshots/descriptions with marked levels

**Inputs:** Setup JSON from Claude, current price data
**Outputs:** Monitoring reports, visualization confirmations, re-validation triggers

**Communication Protocol:**
```bash
# Claude → Gemini (new setup)
echo '{"action":"draw","symbol":"EURUSD","levels":{...}}' | gemini --prompt -

# Gemini → Claude (monitoring report)
# Gemini calls: claude -p "Monitor report: EURUSD price 1.0855..."
```

---

### TradingView MCP — Data Source
**Responsibilities:**
- Provide OHLCV data for all timeframes
- Real-time price feeds
- Symbol metadata

**Data Format:** Standard OHLCV (Open, High, Low, Close, Volume) with Unix timestamp

---

### ntfy — Notification System
**Topics by priority:**
- `trading-agent-critical` — Entry/SL/TP events
- `trading-agent-setup` — New setup alerts
- `trading-agent-status` — 5-min status updates

**Server:** https://ntfy.sh (public) or self-hosted
**Configuration:** `config.json → notifications.ntfy_topic`

---

## SMC Concepts — Implementation Specification

### Liquidity Zones
- **Buy-side liquidity (BSL)**: Above equal highs, above swing highs, above trendline
- **Sell-side liquidity (SSL)**: Below equal lows, below swing lows, below trendline
- **Detection**: Find N consecutive candles with highs/lows within 0.1% of each other

### Break of Structure (BOS)
- **Bullish BOS**: Close above a previous swing high (confirms uptrend)
- **Bearish BOS**: Close below a previous swing low (confirms downtrend)
- **Significance**: BOS in direction of HTF trend = continuation

### Change of Character (CHoCH)
- **Bullish CHoCH**: In a downtrend, price closes above the most recent swing high
- **Bearish CHoCH**: In an uptrend, price closes below the most recent swing low
- **Significance**: First sign of trend reversal — high-probability entry signal

### Order Blocks (OB)
- **Bullish OB**: Last bearish (red) candle before a bullish BOS impulse
- **Bearish OB**: Last bullish (green) candle before a bearish BOS impulse
- **Zone**: OB body (open-close range), extended until tested
- **Validity**: OB remains valid until price closes through it

### Fair Value Gaps (FVG / Imbalance)
- **Bullish FVG**: Candle[1].low > Candle[-1].high (gap between candles 1 and 3)
- **Bearish FVG**: Candle[1].high < Candle[-1].low
- **Target**: Price tends to return to fill FVGs before continuing

### Premium & Discount
- **Range**: From swing low to swing high
- **50% level (Equilibrium)**: Fair value
- **Premium zone (>50%)**: Above equilibrium — look for short setups
- **Discount zone (<50%)**: Below equilibrium — look for long setups
- **Rule**: Only buy in discount, only sell in premium (relative to HTF)

---

## Setup Validation Matrix

A setup is HIGH PROBABILITY when:

| Condition | Weight |
|-----------|--------|
| 1D trend aligned with trade direction | Required |
| 4H BOS confirms direction | Required |
| Entry at 4H Order Block | High |
| FVG present at/above entry | High |
| 15m CHoCH as entry trigger | High |
| Liquidity swept before entry | High |
| Entry in 1D discount/premium zone | Medium |
| London or NY session | Medium |
| R:R > 1:3 | High |

**Minimum for trade publication: Required conditions + 3 High/Medium**

---

## Risk Management

| Parameter | Rule |
|-----------|------|
| Max risk per trade | 1% of account |
| Max simultaneous setups | 3 |
| Minimum R:R | 1:2 |
| Preferred R:R | 1:3 or better |
| SL placement | Below/above OB (with buffer) |
| TP1 | 1:1 R:R (close 30%) |
| TP2 | 1:2 R:R (close 40%) |
| TP3 | Full target / swing high/low (close 30%) |
| News filter | No new positions 30 min before high-impact news |

---

## Session Schedule (UTC)

```
00:00 ─── Tokyo Opens
           JPY pairs: USDJPY, EURJPY, GBPJPY, AUDJPY, CADJPY
           Low volatility. Good for range-based setups.

07:00 ─── London Opens
           EUR/GBP pairs: EURUSD, GBPUSD, EURGBP, EURJPY, EURCHF
           High volatility. Liquidity grabs common at open.

12:00 ─── New York Opens (London-NY Overlap begins)
           USD pairs: EURUSD, GBPUSD, USDJPY, USDCAD, USDCHF
           HIGHEST volatility. Best setups of the day.
           London positions often close = reversals possible.

16:00 ─── London Closes (Overlap ends)
           Reduced volatility. Avoid new entries.

21:00 ─── New York Closes
           Markets quiet until Tokyo.
```

---

## Communication Between Agents

### Claude → Gemini (Setup Drawing)
```json
{
  "action": "draw_setup",
  "symbol": "EURUSD",
  "timeframe": "4H",
  "instruction": "Draw the following on the EURUSD 4H chart:",
  "elements": {
    "order_blocks": [{"zone": [1.0845, 1.0860], "type": "bullish", "label": "4H Bullish OB"}],
    "fvg": [{"zone": [1.0860, 1.0875], "type": "bullish", "label": "FVG"}],
    "liquidity_zones": [{"level": 1.0820, "type": "ssl", "label": "Equal Lows SSL"}],
    "entry_box": {"from": 1.0845, "to": 1.0860, "color": "green"},
    "sl_line": {"level": 1.0815, "color": "red", "label": "SL"},
    "tp_lines": [
      {"level": 1.0920, "color": "blue", "label": "TP1"},
      {"level": 1.0975, "color": "blue", "label": "TP2"},
      {"level": 1.1050, "color": "blue", "label": "TP3"}
    ]
  }
}
```

### Gemini → Claude (Monitoring Report)
```
MONITORING_REPORT | 2026-05-04 09:15 UTC
─────────────────────────────────────────
EURUSD
  Current Price: 1.0855
  Entry Zone: 1.0845 – 1.0860
  Distance: 0 pips (INSIDE ENTRY ZONE)
  Status: ⚠️ RE-VALIDATION REQUIRED
  Action: Triggering Claude re-validation

GBPUSD  
  Current Price: 1.2720
  Entry Zone: 1.2680 – 1.2700
  Distance: 20 pips (approaching)
  Status: WATCHING
  Action: None

BTCUSDT
  Current Price: 64800
  Entry Zone: 63000 – 63500
  Distance: 1300 (far)
  Status: WAITING
  Action: None
─────────────────────────────────────────
Active Setups: 3 | Alerts Sent: 1
```

---

## File Structure

```
trading-agent/
├── CLAUDE.md                    # Agent instructions (you are here)
├── config.json                  # Agent configuration
├── .claude/
│   ├── agent.md                 # This file — full agent spec
│   ├── settings.json            # Claude Code settings
│   └── trade_memory.json        # Unified trade memory
├── tools/
│   ├── __init__.py
│   ├── market_scanner.py        # Session-based market scanner
│   ├── smc_analyzer.py          # SMC + TA analysis engine
│   ├── tradingview_client.py    # TradingView MCP data client
│   ├── gemini_visualizer.py     # Gemini CLI integration
│   ├── notify.py                # ntfy push notification system
│   └── update_memory.py         # Memory update utility
├── memory/
│   ├── trades.json              # Historical completed trades
│   ├── active_setups.json       # Currently monitored setups
│   └── learnings.md             # Extracted patterns and insights
└── scripts/
    ├── run_analysis.sh          # Single full analysis run
    ├── monitor_loop.sh          # 5-minute monitoring daemon
    ├── start_agent.sh           # Start agent (analysis + monitor)
    └── setup.sh                 # First-time environment setup
```

---

## Deployment Notes

- Run `bash scripts/setup.sh` once to install dependencies
- Start with `bash scripts/start_agent.sh`
- Monitor loop runs as background process; logs to `logs/monitor.log`
- All times stored in UTC internally; display in user's local timezone
- ntfy topic is configurable in `config.json`
