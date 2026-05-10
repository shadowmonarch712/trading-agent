"""
Chart Drawer — Draws SMC analysis directly on TradingView via MCP draw_shape calls.
Replaces the Gemini visualization layer with direct chart markup.

Visual style matches how ICT/SMC traders mark charts:
  - OBs        : filled rectangles (blue=bullish, orange=bearish), body origin to future
  - FVGs       : lighter filled rectangles (teal=bullish, pink=bearish)
  - Premium/Discount : large semi-transparent zones spanning chart history
  - BOS/CHoCH  : single dashed horizontal lines (not clusters)
  - BSL/SSL    : one dashed line per side (highest BSL, lowest SSL only)
  - Entry zone : amber rectangle
  - SL         : solid red line
  - TPs        : solid teal/green lines
"""

import json
import sys
import time
import argparse
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))
from tools.tradingview_client import MCPClient

ACTIVE_SETUPS_FILE = BASE_DIR / "memory" / "active_setups.json"
CONFIG_FILE        = BASE_DIR / "config.json"


# ── SMC color palette ─────────────────────────────────────────────────────────
# TradingView fill uses: background="#RRGGBB" + transparency=0..100
# (100 = fully transparent, 0 = opaque)
_C = {
    "ob_bull":   {"border": "#1E53E5", "fill": "#1E53E5", "tfill": 80},   # blue
    "ob_bear":   {"border": "#FF6D00", "fill": "#FF4400", "tfill": 80},   # orange
    "fvg_bull":  {"border": "#00BCD4", "fill": "#009999", "tfill": 85},   # teal
    "fvg_bear":  {"border": "#E91E63", "fill": "#CC1155", "tfill": 85},   # pink
    "premium":   {"border": "#FF0000", "fill": "#FF0000", "tfill": 88},   # red zone
    "discount":  {"border": "#4CAF50", "fill": "#4CAF50", "tfill": 88},   # green zone
    "eq":        "#546E7A",    # gray dashed
    "bos":       "#90A4AE",    # light gray dashed
    "choch":     "#FFC107",    # amber dashed
    "bsl":       "#64B5F6",    # light blue dashed (buy-side liquidity)
    "ssl":       "#EF9A9A",    # light red dashed (sell-side liquidity)
    "entry":     {"border": "#FFB300", "fill": "#CC8800", "tfill": 80},   # amber
    "sl":        "#F44336",    # red
    "tp":        ["#26C6DA", "#00E676", "#69F0AE"],            # teal, green, light green
    "price":     "#FFFFFF",    # white
}


def _ts(ts) -> int:
    try:
        if isinstance(ts, (int, float)):
            return int(ts)
        dt = datetime.fromisoformat(str(ts).replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return int(datetime.now(timezone.utc).timestamp())


def _future(days: int = 3) -> int:
    return int((datetime.now(timezone.utc) + timedelta(days=days)).timestamp())


def _past(days: int = 60) -> int:
    return int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())


class ChartDrawer:

    def __init__(self):
        self._client = MCPClient()

    def connect(self) -> bool:
        if not self._client.connect():
            return False
        # Prime the chart API before any draw calls
        self._client.call_tool("chart_get_state", {}, timeout=8)
        time.sleep(1.0)
        return True

    def disconnect(self):
        self._client.disconnect()

    # ── Low-level draw primitives ──────────────────────────────────────────────

    def _rect(self, t1: int, p_hi: float, t2: int, p_lo: float,
              border: str, fill: str, transparency: int = 80,
              label: str = "", lw: int = 2):
        self._client.call_tool("draw_shape", {
            "shape": "rectangle",
            "point":  {"time": t1, "price": p_hi},
            "point2": {"time": t2, "price": p_lo},
            "overrides": json.dumps({
                "linecolor":    border,
                "linewidth":    lw,
                "background":   fill,
                "transparency": transparency,
            }),
            "text": label,
        })
        time.sleep(0.25)

    def _hline(self, price: float, color: str, label: str = "",
               dashed: bool = False, lw: int = 1):
        self._client.call_tool("draw_shape", {
            "shape": "horizontal_line",
            "point": {"time": 1, "price": price},
            "overrides": json.dumps({
                "linecolor": color,
                "linewidth": lw,
                "linestyle": 2 if dashed else 0,  # 0=solid, 2=dashed
            }),
            "text": label,
        })

    def clear(self):
        self._client.call_tool("draw_clear", {}, timeout=15)
        time.sleep(1.5)   # TradingView needs time to settle after a full clear

    # ── SMC drawing components ─────────────────────────────────────────────────

    def _draw_ob(self, ob: dict, future: int):
        lo, hi = sorted(ob["zone"])
        t1 = _ts(ob.get("timestamp", 0)) or _past(30)
        c = _C["ob_bull"] if ob["type"] == "bullish" else _C["ob_bear"]
        label = "Bull OB" if ob["type"] == "bullish" else "Bear OB"
        self._rect(t1, hi, future, lo, c["border"], c["fill"], c["tfill"], label, lw=2)

    def _draw_fvg(self, fvg: dict, future: int):
        lo, hi = sorted(fvg["zone"])
        t1 = _ts(fvg.get("timestamp", 0)) or _past(7)
        c = _C["fvg_bull"] if fvg["type"] == "bullish" else _C["fvg_bear"]
        label = "Bull FVG" if fvg["type"] == "bullish" else "Bear FVG"
        self._rect(t1, hi, future, lo, c["border"], c["fill"], c["tfill"], label, lw=1)

    def _draw_premium_discount(self, zones: dict, future: int):
        x1 = _past(60)
        prem = zones.get("premium_zone")
        disc = zones.get("discount_zone")
        eq   = zones.get("equilibrium")
        if prem and len(prem) == 2:
            lo, hi = sorted(prem)
            c = _C["premium"]
            self._rect(x1, hi, future, lo, c["border"], c["fill"], c["tfill"], "Premium")
        if disc and len(disc) == 2:
            lo, hi = sorted(disc)
            c = _C["discount"]
            self._rect(x1, hi, future, lo, c["border"], c["fill"], c["tfill"], "Discount")
        if eq:
            self._hline(eq, _C["eq"], "EQ", dashed=True)

    def _draw_bos_choch(self, bos_choch: dict):
        # Draw only the most recent BOS and CHoCH — no line clusters
        for b in bos_choch.get("bos", [])[:1]:
            level = b.get("broken_level")
            if level:
                self._hline(level, _C["bos"], "BOS", dashed=True)
        for c in bos_choch.get("choch", [])[:1]:
            level = c.get("broken_level")
            if level:
                self._hline(level, _C["choch"], "CHoCH", dashed=True)

    def _draw_liquidity(self, liquidity: dict):
        # One line per side only (highest equal high = BSL, lowest equal low = SSL)
        eq_highs = liquidity.get("equal_highs", [])
        eq_lows  = liquidity.get("equal_lows", [])
        if eq_highs:
            self._hline(max(eq_highs), _C["bsl"], "BSL", dashed=True)
        if eq_lows:
            self._hline(min(eq_lows), _C["ssl"], "SSL", dashed=True)

    def _draw_entry_sl_tp(self, entry: list, sl: float, tps: list, t1_ob: int, future: int):
        if entry and len(entry) == 2:
            lo, hi = sorted(entry)
            c = _C["entry"]
            self._rect(t1_ob, hi, future, lo, c["border"], c["fill"], c["tfill"], "Entry Zone", lw=2)
        if sl:
            self._hline(sl, _C["sl"], "SL", dashed=False, lw=2)
        for i, tp in enumerate(tps[:3]):
            level = tp["level"] if isinstance(tp, dict) else tp
            label = tp.get("label", f"TP{i+1}") if isinstance(tp, dict) else f"TP{i+1}"
            self._hline(level, _C["tp"][i], label, dashed=False, lw=1)

    # ── Public high-level methods ──────────────────────────────────────────────

    def draw_structure(self, structure: dict):
        """
        Draw structure-only analysis (no confirmed trade setup).
        Shows 1D premium/discount context + 4H OBs, FVGs, BOS/CHoCH, liquidity.
        Called when a pair was analyzed but scored below threshold.
        """
        future = _future(3)
        price  = structure.get("live_price", 0)
        tf4h   = structure.get("4H", {})
        tf1d   = structure.get("1D", {})

        print(f"[Draw] Clearing chart...")
        self.clear()

        zones_1d = tf1d.get("zones", {})
        if zones_1d:
            print(f"[Draw] 1D Premium/Discount zones...")
            self._draw_premium_discount(zones_1d, future)

        obs_4h = tf4h.get("order_blocks", [])
        print(f"[Draw] {len(obs_4h)} Order Block(s) (4H)...")
        for ob in obs_4h:
            self._draw_ob(ob, future)

        fvgs_4h = tf4h.get("fvgs", [])
        print(f"[Draw] {len(fvgs_4h)} FVG(s) (4H)...")
        for fvg in fvgs_4h:
            self._draw_fvg(fvg, future)

        bos_choch_4h = tf4h.get("bos_choch", {})
        n_bos   = len(bos_choch_4h.get("bos", []))
        n_choch = len(bos_choch_4h.get("choch", []))
        if n_bos or n_choch:
            print(f"[Draw] BOS ({n_bos}) / CHoCH ({n_choch}) (4H)...")
            self._draw_bos_choch(bos_choch_4h)

        liq_1d = tf1d.get("liquidity", {})
        print(f"[Draw] 1D Liquidity (BSL/SSL)...")
        self._draw_liquidity(liq_1d)

        if price:
            self._hline(price, _C["price"], f"Price {price}", dashed=False)

        bias = structure.get("bias", "?")
        print(f"[Draw] ✅ Structure drawn — Bias: {bias} | Price: {price}")

    def draw_setup(self, setup: dict):
        """
        Draw a confirmed trade setup: OBs, FVGs, entry zone, SL, TPs, liquidity.
        Called when a high-scoring setup is found.
        """
        future = _future(3)
        gi     = setup.get("gemini_drawing_instructions", {})

        entry    = gi.get("entry_zone", [])
        sl       = gi.get("sl")
        tps      = setup.get("take_profits", [])
        obs      = gi.get("order_blocks") or setup.get("order_blocks", [])
        fvgs     = gi.get("fvg") or gi.get("fvgs") or setup.get("fvgs", [])
        liq      = gi.get("liquidity_zones", {})
        eq_highs = liq.get("equal_highs", [])
        eq_lows  = liq.get("equal_lows", [])

        t1_ob = min((_ts(o.get("timestamp", 0)) for o in obs), default=0) or _past(14)

        print(f"[Draw] Clearing chart...")
        self.clear()

        print(f"[Draw] {len(obs)} Order Block(s)...")
        for ob in obs:
            self._draw_ob(ob, future)

        print(f"[Draw] {len(fvgs)} FVG(s)...")
        for fvg in fvgs:
            self._draw_fvg(fvg, future)

        print(f"[Draw] Entry zone, SL, TPs...")
        self._draw_entry_sl_tp(entry, sl, tps, t1_ob, future)

        if eq_highs:
            self._hline(max(eq_highs), _C["bsl"], "BSL", dashed=True)
        if eq_lows:
            self._hline(min(eq_lows), _C["ssl"], "SSL", dashed=True)

        bias  = setup.get("bias", "?")
        score = setup.get("score", "?")
        rr    = setup.get("risk_reward", "?")
        print(f"[Draw] ✅ Setup drawn — {bias} | Score: {score}/10 | R:R: {rr}:1")

    # ── Monitoring (pure math — no AI needed) ─────────────────────────────────

    @staticmethod
    def check_setup_status(setup: dict, current_price: float) -> dict:
        entry      = setup.get("entry_zone", {})
        entry_from = entry.get("from", 0)
        entry_to   = entry.get("to", 0)
        sl         = setup.get("stop_loss", 0)
        tps        = setup.get("take_profits", [])
        bias       = setup.get("bias", "BULLISH")

        in_entry  = entry_from <= current_price <= entry_to
        dist      = min(abs(current_price - entry_from), abs(current_price - entry_to))
        dist_pct  = round(dist / current_price * 100, 4) if current_price > 0 else 999.0

        sl_hit  = (bias == "BULLISH" and current_price <= sl) or \
                  (bias == "BEARISH" and current_price >= sl)
        tp1_hit = False
        if tps:
            tp1     = tps[0]["level"] if isinstance(tps[0], dict) else tps[0]
            tp1_hit = (bias == "BULLISH" and current_price >= tp1) or \
                      (bias == "BEARISH" and current_price <= tp1)

        if sl_hit:
            action = "SL_HIT"
        elif tp1_hit:
            action = "TP1_HIT"
        elif in_entry:
            action = "ENTER"
        elif dist_pct < 0.05:
            action = "APPROACHING"
        else:
            action = "WAIT"

        return {
            "symbol":          setup.get("symbol"),
            "setup_id":        setup.get("id"),
            "current_price":   current_price,
            "in_entry_zone":   in_entry,
            "distance_percent": dist_pct,
            "sl_hit":          sl_hit,
            "tp1_hit":         tp1_hit,
            "action":          action,
            "structure_valid": True,
            "notes":           f"Price {current_price} | Entry {entry_from}–{entry_to}",
        }


def _load_active_setups() -> list:
    if not ACTIVE_SETUPS_FILE.exists():
        return []
    with open(ACTIVE_SETUPS_FILE) as f:
        return json.load(f).get("setups", [])


def _run_monitor() -> list:
    """Check all active setups against current prices. Returns status reports."""
    from tools.tradingview_client import get_current_price

    setups  = _load_active_setups()
    active  = [s for s in setups if s.get("status") in ("PENDING", "ACTIVE")]
    reports = []

    if not active:
        print("[Monitor] No active setups.")
        return []

    print(f"[Monitor] Checking {len(active)} setup(s)...")
    for setup in active:
        symbol = setup["symbol"]
        price  = get_current_price(symbol)
        report = ChartDrawer.check_setup_status(setup, price)
        reports.append(report)
        print(f"  [{symbol}] Price: {price} | Action: {report['action']} | Dist: {report['distance_percent']}%")

    return reports


def main():
    parser = argparse.ArgumentParser(description="SMC Chart Drawer — direct TradingView markup")
    parser.add_argument("--symbol",         help="Symbol to draw")
    parser.add_argument("--draw-setup",     action="store_true", help="Draw active setup for symbol")
    parser.add_argument("--draw-structure", action="store_true", help="Draw structure-only analysis")
    parser.add_argument("--structure-file", metavar="PATH",      help="Structure JSON file path")
    parser.add_argument("--monitor",        action="store_true", help="Check all active setups (no drawing)")
    args = parser.parse_args()

    if args.monitor:
        reports = _run_monitor()
        print(json.dumps(reports, indent=2))
        return

    if args.draw_structure and args.structure_file and args.symbol:
        with open(args.structure_file) as f:
            structure = json.load(f)
        drawer = ChartDrawer()
        if not drawer.connect():
            print("[Draw] ❌ TradingView not reachable", file=sys.stderr)
            sys.exit(1)
        try:
            drawer.draw_structure(structure)
        finally:
            drawer.disconnect()
        return

    if args.draw_setup and args.symbol:
        setups = _load_active_setups()
        setup  = next((s for s in setups if s["symbol"] == args.symbol), None)
        if not setup:
            print(f"[Draw] No active setup for {args.symbol}", file=sys.stderr)
            sys.exit(1)
        drawer = ChartDrawer()
        if not drawer.connect():
            print("[Draw] ❌ TradingView not reachable", file=sys.stderr)
            sys.exit(1)
        try:
            drawer.draw_setup(setup)
        finally:
            drawer.disconnect()
        return

    parser.print_help()


if __name__ == "__main__":
    main()
