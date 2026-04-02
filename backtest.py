"""
Signal Backtester — uses Bybit public kline API (no key required)
------------------------------------------------------------------
Loads signals.json, fetches 1-min candles around each signal's timestamp,
measures price at +5m / +15m / +30m / +60m, then aggregates win rates and
average returns by alert type, direction, and repeat count.

Requirements:
    pip install requests tabulate
"""

import json
import math
import sys
import time
from datetime import datetime, timezone
from collections import defaultdict

import requests
from tabulate import tabulate

# ─────────────────────────────────────────────
#  CONFIG
# ─────────────────────────────────────────────
SIGNALS_FILE   = "signals.json"
OUTPUT_FILE    = "backtest_results.json"
TIMEFRAMES     = [5, 15, 30, 60]        # minutes after signal to measure
REQUEST_DELAY  = 0.15                   # seconds between API calls (be polite)
# ─────────────────────────────────────────────

BYBIT_URL = "https://api.bybit.com/v5/market/kline"


def iso_to_ms(ts: str) -> int:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return int(dt.timestamp() * 1000)


def fetch_candles(symbol: str, start_ms: int, limit: int = 65) -> list | None:
    """
    Fetch 1-min candles from Bybit starting at start_ms (ascending order).
    Tries spot first, then linear (perps).
    Returns list of candles: [startTime(ms), open, high, low, close, volume, ...]
    """
    for category in ("spot", "linear"):
        params = {
            "category": category,
            "symbol":   symbol,
            "interval": "1",
            "start":    start_ms,
            "limit":    limit,
        }
        try:
            r = requests.get(BYBIT_URL, params=params, timeout=10)
            data = r.json()
            if data.get("retCode") == 0:
                candles = data["result"]["list"]
                if candles:
                    # Bybit returns newest→oldest when no start; ascending when start given
                    # Ensure ascending order
                    candles.sort(key=lambda c: int(c[0]))
                    return candles
        except Exception:
            pass
    return None


def pair_to_symbol(pair: str) -> str:
    """'NMR/USDT' → 'NMRUSDT'"""
    return pair.replace("/", "")


def measure_signal(signal: dict) -> dict | None:
    """
    For one signal, fetch candles and return price changes at each timeframe.
    Returns None if data is unavailable.
    """
    symbol   = pair_to_symbol(signal["pair"])
    start_ms = iso_to_ms(signal["timestamp"])

    candles = fetch_candles(symbol, start_ms, limit=65)
    if not candles or len(candles) < 2:
        return None

    # Entry price = close of the first candle (the signal's own candle)
    entry_price = float(candles[0][4])
    if entry_price == 0:
        return None

    results = {"entry_price": entry_price}

    for tf in TIMEFRAMES:
        if tf < len(candles):
            price_at_tf = float(candles[tf][4])
            pct_change  = (price_at_tf - entry_price) / entry_price * 100
            results[f"return_{tf}m"] = round(pct_change, 4)
        else:
            results[f"return_{tf}m"] = None

    # Win = price moved in signal direction
    direction = signal["direction"]
    for tf in TIMEFRAMES:
        ret = results.get(f"return_{tf}m")
        if ret is not None:
            if direction == "BUY":
                results[f"win_{tf}m"] = ret > 0
            elif direction == "SELL":
                results[f"win_{tf}m"] = ret < 0
            else:
                results[f"win_{tf}m"] = None
        else:
            results[f"win_{tf}m"] = None

    return results


def avg(values):
    clean = [v for v in values if v is not None]
    return round(sum(clean) / len(clean), 4) if clean else None


def win_rate(wins):
    clean = [v for v in wins if v is not None]
    return round(sum(clean) / len(clean) * 100, 1) if clean else None


def percentile(data: list[float], p: float) -> float:
    """Returns the p-th percentile (0–100) of a sorted list."""
    if not data:
        return 0.0
    sorted_data = sorted(data)
    n = len(sorted_data)
    idx = (p / 100) * (n - 1)
    lo, hi = int(math.floor(idx)), int(math.ceil(idx))
    return round(sorted_data[lo] + (sorted_data[hi] - sorted_data[lo]) * (idx - lo), 4)


def distribution(measured: list[dict], tf: int) -> dict:
    """Return distribution stats for returns at a given timeframe."""
    rets = sorted([m[f"return_{tf}m"] for m in measured if m.get(f"return_{tf}m") is not None])
    if not rets:
        return {}

    total = sum(rets)
    top10_threshold = percentile(rets, 90)
    top10_sum = sum(r for r in rets if r >= top10_threshold)
    top10_pct = round(top10_sum / total * 100, 1) if total != 0 else None

    return {
        "min":      round(rets[0], 4),
        "p10":      percentile(rets, 10),
        "p25":      percentile(rets, 25),
        "median":   percentile(rets, 50),
        "p75":      percentile(rets, 75),
        "p90":      percentile(rets, 90),
        "max":      round(rets[-1], 4),
        "top10%_contribution": top10_pct,  # % of total gain from top 10% trades
    }


def aggregate(measured: list[dict], label: str) -> dict:
    """Aggregate stats across a list of measured signal results."""
    row = {"group": label, "n": len(measured)}
    for tf in TIMEFRAMES:
        rets = [m[f"return_{tf}m"] for m in measured]
        wins = [m[f"win_{tf}m"]    for m in measured]
        row[f"avg_ret_{tf}m"] = avg(rets)
        row[f"win%_{tf}m"]    = win_rate(wins)
        row[f"dist_{tf}m"]    = distribution(measured, tf)
    return row


# ── Main ──────────────────────────────────────────────────────────────────────

def print_summary_table(groups: list[dict]):
    headers = ["Group", "N"] + [f"WR {tf}m%" for tf in TIMEFRAMES] + [f"AvgRet {tf}m%" for tf in TIMEFRAMES]
    rows = []
    for g in groups:
        row = [g["group"], g["n"]]
        row += [g.get(f"win%_{tf}m", "—") for tf in TIMEFRAMES]
        row += [g.get(f"avg_ret_{tf}m", "—") for tf in TIMEFRAMES]
        rows.append(row)
    print(tabulate(rows, headers=headers, tablefmt="rounded_outline", floatfmt=".2f"))


def print_distribution_table(groups: list[dict], tf: int):
    print(f"\n── Return distribution at +{tf}m ──────────────────────────────────────────────")
    headers = ["Group", "N", "Min", "P10", "P25", "Median", "P75", "P90", "Max", "Top10% drives"]
    rows = []
    for g in groups:
        d = g.get(f"dist_{tf}m", {})
        if not d:
            continue
        top10 = f"{d['top10%_contribution']}%" if d["top10%_contribution"] is not None else "—"
        rows.append([
            g["group"], g["n"],
            d.get("min"),  d.get("p10"), d.get("p25"),
            d.get("median"), d.get("p75"), d.get("p90"),
            d.get("max"),  top10,
        ])
    print(tabulate(rows, headers=headers, tablefmt="rounded_outline", floatfmt=".2f"))


def main():
    cached = "--cached" in sys.argv

    if cached:
        print(f"[backtest] Loading cached results from {OUTPUT_FILE}...")
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        enriched = saved["signals"]
        print(f"[backtest] Loaded {len(enriched)} measured signals.\n")
    else:
        with open(SIGNALS_FILE, encoding="utf-8") as f:
            data = json.load(f)

        all_signals = []
        for coin_data in data["coins"].values():
            all_signals.extend(coin_data["calls"])

        print(f"[backtest] Loaded {len(all_signals)} signals from {SIGNALS_FILE}")
        print(f"[backtest] Fetching candle data from Bybit (~{len(all_signals) * REQUEST_DELAY:.0f}s)...\n")

        enriched = []
        skipped  = 0

        for i, sig in enumerate(all_signals, 1):
            result = measure_signal(sig)
            time.sleep(REQUEST_DELAY)

            if result is None:
                skipped += 1
                print(f"  [{i}/{len(all_signals)}] {sig['pair']} — no data, skipping")
                continue

            enriched.append({**sig, **result})

            if i % 25 == 0:
                print(f"  [{i}/{len(all_signals)}] processed...")

        print(f"\n[backtest] Done. {len(enriched)} measured, {skipped} skipped.\n")

    # ── Segment by groups ─────────────────────────────────────────
    def seg(key, val): return [e for e in enriched if e.get(key) == val]

    groups = []
    groups.append(aggregate(enriched, "ALL SIGNALS"))

    for d in ("BUY", "SELL"):
        subset = seg("direction", d)
        if subset: groups.append(aggregate(subset, f"Direction: {d}"))

    for t in ("Big Move Alert", "Fast Move Alert"):
        subset = seg("alert_type", t)
        if subset: groups.append(aggregate(subset, f"Type: {t}"))

    for d in ("BUY", "SELL"):
        for t in ("Big Move Alert", "Fast Move Alert"):
            subset = [e for e in enriched if e["direction"] == d and e["alert_type"] == t]
            if subset: groups.append(aggregate(subset, f"{d} {t.split()[0]} Move"))

    for rc in (1, 2, 3):
        op = (lambda e, rc=rc: e["repeat_count"] == rc) if rc < 3 else (lambda e: e["repeat_count"] >= 3)
        label = f"Repeat: x{rc}" if rc < 3 else "Repeat: x3+"
        subset = [e for e in enriched if op(e)]
        if subset: groups.append(aggregate(subset, label))

    # ── Print tables ──────────────────────────────────────────────
    print_summary_table(groups)

    for tf in TIMEFRAMES:
        print_distribution_table(groups, tf)

    # ── Save full results ─────────────────────────────────────────
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump({"summary": groups, "signals": enriched}, f, indent=2, default=str)

    print(f"\n[backtest] Full results saved → {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
