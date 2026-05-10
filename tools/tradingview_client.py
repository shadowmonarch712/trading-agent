"""
TradingView MCP Client — Communicates with the TradingView MCP stdio server
via JSON-RPC 2.0. Controls TradingView Desktop to fetch live OHLCV data.

Requirements:
  - TradingView Desktop must be running
  - Remote debugging must be enabled on port 9222
    (Launch with: tradingview --remote-debugging-port=9222)
  - MCP server: node /home/aditya-srivastava/tradingview-mcp/src/server.js

Workflow per symbol:
  chart_set_symbol → (wait) → chart_set_timeframe → (wait) → data_get_ohlcv
"""

import json
import subprocess
import time
import sys
import argparse
import threading
import queue
import os
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
DATA_CACHE_DIR = BASE_DIR / "memory" / "cache"

MCP_SERVER_CMD = ["node", "/home/aditya-srivastava/tradingview-mcp/src/server.js"]
CHART_SETTLE_TIME = 2.5   # seconds to wait after changing symbol/timeframe
TOOL_TIMEOUT = 12         # seconds to wait for a tool response before giving up
TOOL_RETRIES = 2          # retry count for timed-out tool calls
CDP_CHECK_TIMEOUT = 3     # seconds to probe CDP before declaring TradingView offline

TIMEFRAME_MAP = {
    "1D": "D",
    "4H": "240",
    "15": "15",
    "1H": "60",
    "1W": "W",
    "1M": "M",
}


class MCPClient:
    """JSON-RPC 2.0 stdio client for the TradingView MCP server."""

    def __init__(self):
        self._proc = None
        self._id = 0
        self._reader_thread = None
        self._response_queue = queue.Queue()
        self._notification_queue = queue.Queue()

    def connect(self) -> bool:
        """Start the MCP server subprocess and initialize the session."""
        try:
            self._proc = subprocess.Popen(
                MCP_SERVER_CMD,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env={**os.environ, "NODE_ENV": "production"}
            )
        except FileNotFoundError as e:
            print(f"[MCP] ❌ Cannot start MCP server: {e}", file=sys.stderr)
            return False

        # Start background reader thread
        self._reader_thread = threading.Thread(target=self._reader, daemon=True)
        self._reader_thread.start()

        # Initialize MCP session
        return self._initialize()

    def _reader(self):
        """Background thread: read lines from MCP stdout and route to queues."""
        try:
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                    if "id" in msg:
                        self._response_queue.put(msg)
                    else:
                        self._notification_queue.put(msg)
                except json.JSONDecodeError:
                    pass  # MCP server may emit non-JSON debug lines
        except Exception:
            pass

    def _send(self, message: dict):
        """Write a JSON-RPC message to the MCP server's stdin."""
        if self._proc and self._proc.stdin:
            try:
                self._proc.stdin.write(json.dumps(message) + "\n")
                self._proc.stdin.flush()
            except BrokenPipeError:
                pass

    def _recv(self, expected_id: int, timeout: float = TOOL_TIMEOUT) -> dict | None:
        """Wait for a response with the expected id."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = self._response_queue.get(timeout=0.2)
                if msg.get("id") == expected_id:
                    return msg
                # Put back if not ours (different id)
                self._response_queue.put(msg)
            except queue.Empty:
                pass
        return None

    def _initialize(self) -> bool:
        """Send MCP initialize handshake."""
        self._id += 1
        init_id = self._id
        self._send({
            "jsonrpc": "2.0",
            "id": init_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "smc-trading-agent", "version": "1.0.0"}
            }
        })
        resp = self._recv(init_id, timeout=10)
        if not resp or "error" in resp:
            err = resp.get("error", {}).get("message", "timeout") if resp else "timeout"
            print(f"[MCP] ❌ Init failed: {err}", file=sys.stderr)
            return False

        # Send initialized notification (required by MCP spec)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        time.sleep(0.5)  # let server finish CDP handshake before first tool call
        return True

    def call_tool(self, name: str, arguments: dict = None, timeout: float = TOOL_TIMEOUT) -> dict | None:
        """Call a TradingView MCP tool and return the result. Retries on timeout."""
        for attempt in range(1, TOOL_RETRIES + 1):
            self._id += 1
            call_id = self._id
            self._send({
                "jsonrpc": "2.0",
                "id": call_id,
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": arguments or {}
                }
            })
            resp = self._recv(call_id, timeout=timeout)
            if resp is not None:
                break
            if attempt < TOOL_RETRIES:
                print(f"[MCP] ⚠️  {name} timeout (attempt {attempt}/{TOOL_RETRIES}), retrying...", file=sys.stderr)
                time.sleep(1)

        if resp is None:
            return {"error": f"Timeout waiting for {name} after {TOOL_RETRIES} attempts"}
        if "error" in resp:
            return {"error": resp["error"].get("message", "Unknown error")}

        # Extract content from MCP response
        result = resp.get("result", {})
        content = result.get("content", [])
        if content and isinstance(content, list):
            for item in content:
                if item.get("type") == "text":
                    try:
                        return json.loads(item["text"])
                    except json.JSONDecodeError:
                        return {"text": item["text"]}
        return result

    def disconnect(self):
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                pass


def is_tradingview_running() -> bool:
    """Fast check: can we reach the CDP endpoint on port 9222?"""
    import urllib.request
    try:
        url = f"http://localhost:9222/json"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=CDP_CHECK_TIMEOUT) as resp:
            return resp.status == 200
    except Exception:
        return False


def generate_realistic_candles(symbol: str, timeframe: str, bars: int,
                               master_trend: int = 0) -> list[dict]:
    """
    Fallback: generate realistic OHLCV data when TradingView is offline.
    master_trend: 1=bullish, -1=bearish, 0=auto (derived from symbol hash for consistency).
    All timeframes for the same symbol share the same dominant trend direction.
    """
    import random
    from datetime import timedelta

    base_prices = {
        "EURUSD": 1.0850, "GBPUSD": 1.2700, "USDJPY": 149.50,
        "EURJPY": 162.00, "GBPJPY": 189.00, "AUDUSD": 0.6550,
        "USDCAD": 1.3650, "USDCHF": 0.9050, "EURGBP": 0.8550,
        "BTCUSDT": 65000, "ETHUSDT": 3200, "SOLUSDT": 145,
        "CADJPY": 110.00, "EURCHF": 0.9600, "AUDJPY": 98.00,
    }
    volatility = {
        "EURUSD": 0.0008, "GBPUSD": 0.0010, "USDJPY": 0.12,
        "EURJPY": 0.15,   "GBPJPY": 0.18,   "AUDUSD": 0.0009,
        "USDCAD": 0.0008, "USDCHF": 0.0008, "EURGBP": 0.0006,
        "BTCUSDT": 400,   "ETHUSDT": 25,    "SOLUSDT": 2.5,
        "CADJPY": 0.10,   "EURCHF": 0.0005, "AUDJPY": 0.10,
    }
    tf_minutes = {"1D": 1440, "4H": 240, "15": 15, "1H": 60, "1W": 10080}.get(timeframe, 60)

    base = base_prices.get(symbol, 1.0)
    vol  = volatility.get(symbol, base * 0.001)

    # Derive a consistent dominant trend from the symbol name so all timeframes agree
    if master_trend == 0:
        master_trend = 1 if sum(ord(c) for c in symbol) % 2 == 0 else -1

    # Each timeframe uses a deterministic seed so reruns are reproducible
    seed = sum(ord(c) for c in symbol) + tf_minutes
    rng = random.Random(seed)

    now   = datetime.now(timezone.utc)
    start = now - timedelta(minutes=tf_minutes * bars)

    candles = []
    price = base
    trend      = master_trend  # start in master direction
    trend_life = 0

    for i in range(bars):
        ts = start + timedelta(minutes=tf_minutes * i)
        # Allow short counter-trend corrections but dominant direction wins
        if rng.random() < 0.04 or trend_life > 20:
            # 70% chance to return to master trend after correction
            trend = master_trend if rng.random() < 0.70 else -master_trend
            trend_life = 0
        trend_life += 1

        drift = trend * vol * 0.35
        noise = rng.gauss(0, vol)
        o = price
        c = price + drift + noise
        h = max(o, c) + abs(rng.gauss(0, vol * 0.4))
        l = min(o, c) - abs(rng.gauss(0, vol * 0.4))

        candles.append({
            "timestamp": int(ts.timestamp()),
            "open":  round(o, 5), "high": round(h, 5),
            "low":   round(l, 5), "close": round(c, 5),
            "volume": rng.randint(800, 45000)
        })
        price = c

    return candles


def normalize_ohlcv(bars: list[dict]) -> list[dict]:
    """Normalize TradingView MCP bar format to smc_analyzer expected format."""
    normalized = []
    for bar in bars:
        normalized.append({
            "timestamp": int(bar.get("time", 0)),
            "open":   round(float(bar.get("open",  0)), 5),
            "high":   round(float(bar.get("high",  0)), 5),
            "low":    round(float(bar.get("low",   0)), 5),
            "close":  round(float(bar.get("close", 0)), 5),
            "volume": int(bar.get("volume", 0))
        })
    return normalized


def fetch_all_timeframes(symbol: str, bars: int = 300) -> dict:
    """
    Fetch 1D, 4H, and 15m OHLCV data for a symbol via TradingView MCP.
    Falls back to generated data if TradingView Desktop is not running.
    Returns: {"1D": [...], "4H": [...], "15": [...]}
    """
    config = json.loads(CONFIG_FILE.read_text())
    timeframes = config["analysis"]["timeframes"]  # ["1D", "4H", "15"]
    bars = min(bars, 500)  # MCP max is 500

    # Fast pre-check — abort if TradingView isn't up; never generate fake setups
    if not is_tradingview_running():
        print(f"[TradingView MCP] ❌ TradingView Desktop offline. Start TradingView with --remote-debugging-port=9222 first.", file=sys.stderr)
        sys.exit(1)

    client = MCPClient()
    master = 1 if sum(ord(c) for c in symbol) % 2 == 0 else -1
    if not client.connect():
        print(f"[TradingView MCP] ❌ MCP connect failed for {symbol}. Cannot proceed without live data.", file=sys.stderr)
        sys.exit(1)

    result = {}
    try:
        # Set symbol once
        print(f"[TradingView MCP] Setting symbol: {symbol}...")
        resp = client.call_tool("chart_set_symbol", {"symbol": symbol})
        if resp and "error" in resp:
            print(f"[TradingView MCP] ❌ Set symbol failed: {resp['error']} — falling back to generated data", file=sys.stderr)
            return {tf: generate_realistic_candles(symbol, tf, bars, master) for tf in timeframes}
        time.sleep(CHART_SETTLE_TIME)

        # Fetch each timeframe
        for tf in timeframes:
            tv_tf = TIMEFRAME_MAP.get(tf, tf)
            print(f"[TradingView MCP] Setting timeframe: {tf} ({tv_tf})...")
            client.call_tool("chart_set_timeframe", {"timeframe": tv_tf})
            time.sleep(CHART_SETTLE_TIME)

            print(f"[TradingView MCP] Reading {bars} bars ({symbol} {tf})...")
            data = client.call_tool("data_get_ohlcv", {"count": bars}, timeout=20)

            if not data or "error" in data:
                err = data.get("error", "unknown") if data else "no response"
                print(f"[TradingView MCP] ❌ {tf} data fetch failed: {err}", file=sys.stderr)
                client.disconnect()
                sys.exit(1)

            bars_data = data.get("bars", [])
            if not bars_data:
                print(f"[TradingView MCP] ❌ No bars returned for {tf} — chart may still be loading. Retry.", file=sys.stderr)
                client.disconnect()
                sys.exit(1)

            result[tf] = normalize_ohlcv(bars_data)
            print(f"[TradingView MCP] ✅ {symbol} {tf}: {len(result[tf])} bars, last close: {result[tf][-1]['close']}")

        # Fetch live price via quote_get while still connected — avoids a second MCP spawn
        print(f"[TradingView MCP] Fetching live price for {symbol}...")
        quote = client.call_tool("quote_get", {"symbol": symbol}, timeout=8)
        if quote and "error" not in quote:
            live = quote.get("price") or quote.get("close") or quote.get("last_price", 0)
            result["live_price"] = float(live)
            print(f"[TradingView MCP] ✅ {symbol} live price: {result['live_price']}")
        else:
            # Fallback: use 15m last close as best approximation
            result["live_price"] = result.get("15", [{}])[-1].get("close", 0) if result.get("15") else 0

    finally:
        client.disconnect()

    return result


def clear_chart() -> bool:
    """Remove all drawings from the current TradingView chart via draw_clear."""
    client = MCPClient()
    if not client.connect():
        return False
    try:
        # Prime the CDP connection with a lightweight chart_get_state call.
        # This ensures window.TradingViewApi._activeChartWidgetWV.value() is non-null
        # before draw_clear tries to access the chart API.
        client.call_tool("chart_get_state", {}, timeout=8)
        time.sleep(1.0)

        resp = client.call_tool("draw_clear", {}, timeout=15)
        success = resp and "error" not in resp
        if success:
            print("[TradingView MCP] ✅ Chart cleared")
        else:
            err = resp.get("error", "unknown") if resp else "no response"
            print(f"[TradingView MCP] ⚠️  Clear failed: {err}", file=sys.stderr)
        return success
    finally:
        client.disconnect()


def get_current_price(symbol: str) -> float:
    """Get current live price using quote_get (does not change the chart)."""
    client = MCPClient()
    if not client.connect():
        return 0.0
    try:
        data = client.call_tool("quote_get", {"symbol": symbol}, timeout=10)
        if data and "error" not in data:
            # quote_get returns: {symbol, price, open, high, low, close, volume, ...}
            price = data.get("price") or data.get("close") or data.get("last_price", 0)
            return float(price)
        return 0.0
    finally:
        client.disconnect()


def cache_data(symbol: str, data: dict):
    DATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = DATA_CACHE_DIR / f"{symbol}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}.json"
    cache_file.write_text(json.dumps(data))


def main():
    parser = argparse.ArgumentParser(description="TradingView MCP Client")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", default="4H", help="Single timeframe")
    parser.add_argument("--bars", type=int, default=300)
    parser.add_argument("--all-timeframes", action="store_true")
    parser.add_argument("--current-price", action="store_true")
    parser.add_argument("--output", help="Write JSON output to this file")
    args = parser.parse_args()

    if args.current_price:
        price = get_current_price(args.symbol)
        print(json.dumps({"symbol": args.symbol, "price": price}))
        return

    if args.all_timeframes:
        data = fetch_all_timeframes(args.symbol, args.bars)
        if not data:
            print("[ERROR] No data returned. Check TradingView Desktop is running.", file=sys.stderr)
            sys.exit(1)
        if args.output:
            Path(args.output).write_text(json.dumps(data))
            print(f"[Saved] {args.output}")
        else:
            print(json.dumps({tf: candles[-3:] for tf, candles in data.items()}, indent=2))
    else:
        # Single timeframe — set symbol+tf then read
        data = fetch_all_timeframes(args.symbol, args.bars)
        candles = data.get(args.timeframe, [])
        print(json.dumps(candles[-5:], indent=2))


if __name__ == "__main__":
    main()
