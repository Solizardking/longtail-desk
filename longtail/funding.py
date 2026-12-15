"""Phoenix 48h funding history next to CEX funding, with spread alerts.

Phoenix: real hourly history from the public Phoenix Eternal API
  GET https://perp-api.phoenix.trade/v1/funding/{symbol}/rates?startTime=<ms>
  and the settlement interval from GET /v1/view/exchange/markets
  (fundingIntervalSeconds, 3600 for every market on 13 Dec 2026), so the
  Phoenix interval is read, not assumed. Fallback for SOL: the 7d series that
  perps.lean.trading/api/market already carries (phoenix_funding.rates).

CEX: CoinGecko /derivatives is a snapshot only (no history endpoint), so the
  CEX side is the current snapshot plus whatever snapshots this server has
  persisted to data/funding_snapshots.jsonl going forward. The CEX interval
  is assumed (8h, or 1h for venues known to settle hourly) and marked with *.
"""
import json
import os
import statistics
import time
import urllib.request
from pathlib import Path

from . import cg, core, storage

PHOENIX_API = os.environ.get("PHOENIX_API", "https://perp-api.phoenix.trade")
DATA_DIR = storage.DATA_DIR
SNAP_FILE = DATA_DIR / "funding_snapshots.jsonl"
SNAP_MIN_SPACING_S = int(os.environ.get("FUNDING_SNAPSHOT_MIN_SPACING_S", 600))
DEFAULT_THRESHOLD_APR = float(os.environ.get("FUNDING_SPREAD_ALERT_APR", 10))
YEAR_S = 365 * 24 * 3600
_MK = {"t": 0, "v": None}


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"accept": "application/json"}), timeout=20) as r:
        return json.loads(r.read())


def phoenix_markets():
    if _MK["v"] is None or time.time() - _MK["t"] > 3600:
        _MK["v"] = {m["symbol"]: m for m in _get(PHOENIX_API + "/v1/view/exchange/markets")}
        _MK["t"] = time.time()
    return _MK["v"]


def phoenix_history(symbol: str, hours: int = 48):
    start_ms = int((time.time() - hours * 3600) * 1000)
    src, interval_s, assumed = None, None, False
    try:
        mk = phoenix_markets().get(symbol)
        interval_s = (mk or {}).get("fundingIntervalSeconds")
        d = _get(f"{PHOENIX_API}/v1/funding/{symbol}/rates?startTime={start_ms}")
        rates, src = d.get("rates") or [], f"Phoenix Eternal API /v1/funding/{symbol}/rates"
    except Exception as e:
        rates = []
        err = f"{type(e).__name__}: {str(e)[:120]}"
        if symbol == "SOL":
            feed = core.solana_perps_feed()
            rates = ((feed.get("phoenix_funding") or {}).get("data") or {}).get("rates") or []
            src = f"perps.lean.trading/api/market phoenix_funding (Phoenix API failed: {err})"
        else:
            return {"symbol": symbol, "error": err, "points": []}
    if not interval_s:
        ts = sorted(r["timestamp"] for r in rates)
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        interval_s = round(statistics.median(gaps) / 60) * 60 if gaps else 3600
        assumed = not gaps
    cutoff = time.time() - hours * 3600
    pts = sorted(({"t": int(r["timestamp"]), "rate_pct": float(r["fundingRatePercentage"])} for r in rates
                  if int(r["timestamp"]) >= cutoff), key=lambda p: p["t"])
    k = YEAR_S / interval_s
    for p in pts:
        p["apr_pct"] = p["rate_pct"] * k
    aprs = [p["apr_pct"] for p in pts]
    stats = None
    if aprs:
        stats = {"n": len(aprs), "latest_apr_pct": aprs[-1], "mean_apr_pct": statistics.fmean(aprs),
                 "min_apr_pct": min(aprs), "max_apr_pct": max(aprs),
                 "first_t": pts[0]["t"], "last_t": pts[-1]["t"],
                 "coverage_h": round((pts[-1]["t"] - pts[0]["t"]) / 3600 + interval_s / 3600, 1)}
    return {"symbol": symbol, "venue": "Phoenix (Solana)", "interval_s": interval_s, "interval_assumed": assumed,
            "source": src, "points": pts, "stats": stats}


def cex_rows(asset: str):
    rows = []
    for t in cg.derivatives():
        if (t.get("index_id") or "").upper() != asset or t.get("contract_type") != "perpetual":
            continue
        oi = t.get("open_interest") or 0
        if oi < core.MIN_CEX_OI_USD or t.get("funding_rate") is None:
            continue
        ih = core._interval_h(t["market"])
        fr = float(t["funding_rate"])
        rows.append({"venue": t["market"], "symbol": t.get("symbol"), "funding_pct_per_interval": fr,
                     "interval_h": ih, "interval_assumed": True, "apr_pct": fr * (24 / ih) * 365,
                     "open_interest_usd": oi, "last_traded_at": t.get("last_traded_at"),
                     "source": "CoinGecko API /derivatives"})
    rows.sort(key=lambda r: -r["open_interest_usd"])
    return rows


def _oi_weighted(rows):
    w = sum(r["open_interest_usd"] for r in rows)
    return sum(r["apr_pct"] * r["open_interest_usd"] for r in rows) / w if w else None


# --- persisted snapshots ----------------------------------------------------

def _last_snapshot_ts():
    last = 0
    for line in storage.iter_lines(SNAP_FILE.name):
        try:
            last = max(last, json.loads(line)["ts"])
        except Exception:
            pass
    return last


def record_snapshot(assets=("SOL", "BTC", "ETH"), force=False):
    """Append one CEX + Phoenix snapshot per asset. Spaced >= SNAP_MIN_SPACING_S."""
    now = int(time.time())
    if not force and now - _last_snapshot_ts() < SNAP_MIN_SPACING_S:
        return {"recorded": False, "reason": f"last snapshot < {SNAP_MIN_SPACING_S}s ago"}
    if storage.write_dir() is None:
        return {"recorded": False, "reason": "no writable data dir"}
    feed = core.solana_perps_feed()
    fund = (feed.get("funding") or {}).get("funding", {})
    n, written = 0, None
    for a in assets:
        rows = cex_rows(a)
        rec = {"ts": now, "asset": a,
               "cex": [{"venue": r["venue"], "apr_pct": r["apr_pct"], "interval_h": r["interval_h"],
                        "interval_assumed": True, "oi_usd": r["open_interest_usd"]} for r in rows],
               "cex_oi_weighted_apr_pct": _oi_weighted(rows),
               "phoenix_live_apr_pct": None, "source": "CoinGecko API /derivatives; perps.lean.trading funding"}
        ph = (fund.get(a) or {}).get("phoenix") or {}
        if ph.get("longFundingRatePerHourPercent") is not None:
            rec["phoenix_live_apr_pct"] = ph["longFundingRatePerHourPercent"] * 24 * 365
        written = storage.append_line(SNAP_FILE.name, json.dumps(rec)) or written
        n += 1
    if written is None:
        return {"recorded": False, "reason": "snapshot write failed (read-only filesystem)"}
    return {"recorded": True, "ts": now, "assets": n, "file": SNAP_FILE.name,
            "ephemeral": written.parent != DATA_DIR}


def load_snapshots(asset, hours=48):
    cutoff = time.time() - hours * 3600
    out = []
    for line in storage.iter_lines(SNAP_FILE.name):
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("asset") == asset and r.get("ts", 0) >= cutoff:
            out.append({"t": r["ts"], "cex_oi_weighted_apr_pct": r.get("cex_oi_weighted_apr_pct"),
                        "phoenix_live_apr_pct": r.get("phoenix_live_apr_pct"), "n_cex": len(r.get("cex", []))})
    out.sort(key=lambda x: x["t"])
    return out


# --- main view ----------------------------------------------------------------

def funding_history(assets=("SOL", "BTC", "ETH"), hours=48, threshold_apr=None, snapshot=True):
    threshold = DEFAULT_THRESHOLD_APR if threshold_apr is None else float(threshold_apr)
    snap = record_snapshot(assets) if snapshot else {"recorded": False, "reason": "disabled"}
    out = {"asof": int(time.time()), "hours": hours, "threshold_apr_pct": threshold, "snapshot": snap,
           "assets": {}, "alerts": [],
           "notes": [
               "Phoenix: real hourly history from the Phoenix public API; interval read from /v1/view/exchange/markets (not assumed).",
               "CEX: CoinGecko /derivatives has no funding history, so CEX is the current snapshot plus snapshots this server persisted (cex_snapshots).",
               "CEX funding interval assumed 8h (1h for venues known to settle hourly); assumed intervals are marked *. An alert on a * row depends on that assumption.",
               "Spread = Phoenix APR minus CEX APR. Excludes fees, borrow, slippage and cross-venue transfer risk.",
           ],
           "sources": {"phoenix": PHOENIX_API + "/v1/funding/{symbol}/rates", "cex": "CoinGecko API /derivatives",
                       "snapshots": "data/funding_snapshots.jsonl (local)"}}
    for a in assets:
        ph = phoenix_history(a, hours)
        rows = cex_rows(a)
        st = ph.get("stats") or {}
        latest, mean = st.get("latest_apr_pct"), st.get("mean_apr_pct")
        for r in rows:
            r["spread_vs_phoenix_latest_apr_pct"] = (latest - r["apr_pct"]) if latest is not None else None
            r["spread_vs_phoenix_48h_mean_apr_pct"] = (mean - r["apr_pct"]) if mean is not None else None
            s = r["spread_vs_phoenix_latest_apr_pct"]
            r["alert"] = s is not None and abs(s) > threshold
            if r["alert"]:
                out["alerts"].append({
                    "asset": a, "cex_venue": r["venue"], "phoenix_apr_pct": latest, "cex_apr_pct": r["apr_pct"],
                    "spread_apr_pct": s, "threshold_apr_pct": threshold,
                    "cex_interval": f"{r['interval_h']}h*" if r["interval_assumed"] else f"{r['interval_h']}h",
                    "direction": "Phoenix longs pay more than CEX longs: short Phoenix / long CEX collects the gap" if s > 0
                                 else "CEX longs pay more: long Phoenix / short CEX collects the gap",
                    "assumption_dependent": r["interval_assumed"],
                    "extreme_value": abs(r["apr_pct"]) > 200,
                })
        oiw = _oi_weighted(rows)
        agg = None
        if latest is not None and oiw is not None:
            agg = {"cex_oi_weighted_apr_pct": oiw, "spread_latest_apr_pct": latest - oiw,
                   "spread_48h_mean_apr_pct": mean - oiw, "alert": abs(latest - oiw) > threshold,
                   "note": "CEX OI-weighted APR uses assumed intervals*"}
        out["assets"][a] = {"phoenix": ph, "cex": rows, "cex_vs_phoenix": agg,
                            "cex_snapshots": load_snapshots(a, hours)}
    out["alerts"].sort(key=lambda x: -abs(x["spread_apr_pct"]))
    out["alert_summary"] = {a: {"venues_over_threshold": sum(1 for x in out["alerts"] if x["asset"] == a),
                                "venues_checked": len(v["cex"]),
                                "aggregate_alert": bool((v["cex_vs_phoenix"] or {}).get("alert"))}
                            for a, v in out["assets"].items()}
    return out
