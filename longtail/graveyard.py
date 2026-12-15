"""Launchpad Graveyard: what share of Solana launchpad tokens still have real
liquidity ~7 and ~30 days after launch, by launchpad.

Sources (CoinGecko onchain, all through cg.get, key server-side only):
  /onchain/categories                         launchpad category discovery
  /onchain/categories/{id}/pools?networks=solana   category leaders (context)
  /onchain/networks/solana/dexes              launch venues (bonding-curve DEX ids)
  /onchain/pools/megafilter?networks=solana&dexes=<launch dex>
      &pool_created_hour_min/max=<cohort window>&sort=pool_created_at_desc
                                              cohort sampling (stratified sub-windows)
  /onchain/pools/megafilter?...&sort=pool_created_at_desc (no age filter)
                                              newest launches, registered for follow-up
  /onchain/networks/solana/tokens/multi/{<=50 mints}?include=top_pools
                                              token-level liveness: total reserve across
                                              ALL pools + token 24h volume + graduation
  /onchain/networks/solana/pools/{addr}/ohlcv/day   decay curves on a small sample

Why token-level: a pump.fun token that graduates leaves its bonding-curve pool
and trades on PumpSwap/Raydium, so judging the launch pool alone would count
every graduate as dead. tokens/multi sums reserve across every pool.

"Alive" = total_reserve_in_usd >= GRAVEYARD_MIN_RESERVE_USD (default 10000)
          AND token 24h volume >= GRAVEYARD_MIN_VOL_USD (default 1000).
"""
import json
import os
import random
import statistics
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import cg, storage

DATA_DIR = storage.DATA_DIR
SNAP_FILE = DATA_DIR / "graveyard_snapshots.jsonl"
LATEST_FILE = DATA_DIR / "graveyard_latest.json"

MIN_RESERVE = float(os.environ.get("GRAVEYARD_MIN_RESERVE_USD", 10000))
MIN_VOL = float(os.environ.get("GRAVEYARD_MIN_VOL_USD", 1000))
STRATA = int(os.environ.get("GRAVEYARD_STRATA", 4))            # sub-windows per cohort
PAGES = int(os.environ.get("GRAVEYARD_PAGES", 2))              # megafilter pages (20 pools) per sub-window; page 2+ only if page 1 was full
OHLCV_SAMPLE = int(os.environ.get("GRAVEYARD_OHLCV_SAMPLE", 3))  # pools per launchpad for decay curves
TRACK_CAP = int(os.environ.get("GRAVEYARD_TRACK_CAP", 300))      # max registered tokens re-checked per run
SNAP_MIN_SPACING_S = int(os.environ.get("GRAVEYARD_SNAPSHOT_MIN_SPACING_S", 600))
TTL = int(os.environ.get("GRAVEYARD_TTL", 600))

# Cohort windows in hours since pool creation.
COHORTS = {"7d": (144, 192), "30d": (672, 768)}

# Launchpad -> its launch (bonding-curve) DEX ids on Solana, as returned by
# /onchain/networks/solana/dexes on 14 Dec 2026, plus the matching
# /onchain/categories id when one exists.
LAUNCHPADS = [
    {"key": "pumpfun", "name": "Pump.fun", "dexes": ["pump-fun"], "category": "pump-fun"},
    {"key": "launchlab", "name": "LetsBonk / Raydium LaunchLab", "dexes": ["raydium-launchlab", "letsbonk-fun"], "category": "letsbonkfun-launchpad"},
    {"key": "meteora-dbc", "name": "Meteora DBC (Believe, others)", "dexes": ["meteora-dbc"], "category": "believeapp-launchpad"},
    {"key": "bags", "name": "Bags.fm", "dexes": ["bags-fm"], "category": None},
    {"key": "moonshot", "name": "Moonshot / Moonit", "dexes": ["moonshot", "moonit"], "category": None},
    {"key": "boop", "name": "Boop.fun", "dexes": ["boop-fun"], "category": "boopfun-launchpad"},
]
LAUNCHPAD_WORDS = ("launchpad", "pump", "bonk", "believe", "boop", "moonshot", "district", "bags", "launchlab", "dbc")

_STATS = {"calls": 0, "cached": 0, "errors": 0}
_LOCK = threading.Lock()
_RESULT: dict = {}  # (min_reserve, min_vol) -> (t, result)


def _get(path, params=None, ttl=TTL):
    """cg.get with a per-run call counter (cache hits are not API calls).
    4xx (e.g. a page past the end) returns None instead of raising."""
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    hit = cg._CACHE.get(cg.BASE + path + qs)
    fresh = bool(hit and time.time() - hit[0] < ttl)
    try:
        out = cg.get(path, params, ttl)
        with _LOCK:
            _STATS["cached" if fresh else "calls"] += 1
        return out
    except urllib.error.HTTPError as e:
        with _LOCK:
            _STATS["calls"] += 1
            _STATS["errors"] += 1
        if 400 <= e.code < 500:
            return None
        raise


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _mint(rel):
    i = (((rel or {}).get("data") or {}).get("id") or "")
    return i.split("_", 1)[1] if "_" in i else i


def _pct(a, b):
    return round(100 * a / b, 1) if b else None


def gt_link(addr):
    return f"https://www.geckoterminal.com/solana/pools/{addr}"


# --- Discovery ------------------------------------------------------------

def launchpad_categories():
    """All /onchain/categories rows that look like launchpads (any chain;
    the category endpoint is not chain-scoped)."""
    rows = []
    for page in range(1, 8):
        d = _get("/onchain/categories", {"page": page}, ttl=3600)
        d = (d or {}).get("data") or []
        if not d:
            break
        rows += d
    out = []
    for c in rows:
        a = c["attributes"]
        t = (c["id"] + " " + a.get("name", "") + " " + (a.get("description") or "")).lower()
        if any(w in t for w in LAUNCHPAD_WORDS) and "hackathon" not in c["id"]:
            out.append({"id": c["id"], "name": a.get("name"), "reserve_usd": _f(a.get("reserve_in_usd")),
                        "h24_volume_usd": _f(a.get("h24_volume_usd")), "description": (a.get("description") or "")[:140]})
    return out


def category_leaders(cat_id, n=5):
    """Top Solana pools of a launchpad category by 24h volume (graduated leaders)."""
    if not cat_id:
        return None
    d = _get(f"/onchain/categories/{cat_id}/pools",
             {"networks": "solana", "sort": "h24_volume_usd_desc", "include": "base_token"}, ttl=TTL)
    if d is None:
        return None
    out = []
    for p in (d.get("data") or [])[:n]:
        a = p["attributes"]
        out.append({"name": a.get("name"), "pool": a.get("address"), "reserve_usd": _f(a.get("reserve_in_usd")),
                    "volume_24h_usd": _f(a.get("h24_volume_usd")), "pool_created_at": a.get("pool_created_at"),
                    "link": gt_link(a.get("address"))})
    return out


# --- Sampling -------------------------------------------------------------

def _megafilter(dexes, page=1, hour_min=None, hour_max=None):
    p = {"networks": "solana", "sort": "pool_created_at_desc", "include": "base_token,dex", "page": page}
    if dexes:
        p["dexes"] = ",".join(dexes)
    if hour_min is not None:
        p["pool_created_hour_min"] = hour_min
    if hour_max is not None:
        p["pool_created_hour_max"] = hour_max
    d = _get("/onchain/pools/megafilter", p, ttl=TTL)
    if not d:
        return []
    names = {i["id"]: i["attributes"] for i in d.get("included") or [] if i.get("type") == "token"}
    rows = []
    for x in d.get("data") or []:
        a, r = x["attributes"], x["relationships"]
        tid = (r.get("base_token") or {}).get("data", {}).get("id")
        tok = names.get(tid, {})
        rows.append({"mint": _mint(r.get("base_token")), "symbol": tok.get("symbol"), "name": tok.get("name") or a.get("name"),
                     "launch_pool": a.get("address"), "launch_dex": ((r.get("dex") or {}).get("data") or {}).get("id"),
                     "launched_at": a.get("pool_created_at"), "launch_pool_reserve_usd": _f(a.get("reserve_in_usd"))})
    return rows


def _strata(lo, hi, n):
    step = (hi - lo) / n
    return [(round(lo + i * step), round(lo + (i + 1) * step)) for i in range(n)]


def sample_cohort(lp, cohort):
    """Stratified sample: STRATA equal sub-windows of the cohort window, up to
    PAGES megafilter pages (20 newest pools each) from each, so the sample spans
    the window instead of clustering at its young edge."""
    lo, hi = COHORTS[cohort]
    windows = _strata(lo, hi, STRATA)

    def win(w):
        got = []
        for pg in range(1, PAGES + 1):
            r = _megafilter(lp["dexes"], pg, w[0], w[1])
            got += r
            if len(r) < 20:
                break
        return got

    with ThreadPoolExecutor(len(windows)) as ex:
        pages = list(ex.map(win, windows))
    seen, rows = set(), []
    for pg in pages:
        for r in pg:
            if r["mint"] and r["mint"] not in seen:
                seen.add(r["mint"])
                rows.append(r)
    return rows, {"windows_h": windows, "rows_returned": sum(len(p) for p in pages), "rows_possible": 20 * PAGES * len(windows),
                  "full_windows": sum(1 for p in pages if len(p) >= 20 * PAGES)}


def token_state(mints):
    """Token-level state via tokens/multi (50 per call on this plan)."""
    out, mints = {}, list(dict.fromkeys(m for m in mints if m))
    batches = [mints[i:i + 50] for i in range(0, len(mints), 50)]

    def one(b):
        return _get("/onchain/networks/solana/tokens/multi/" + ",".join(b), {"include": "top_pools"}, ttl=TTL)

    with ThreadPoolExecutor(min(8, len(batches) or 1)) as ex:
        for d in ex.map(one, batches):
            for t in (d or {}).get("data") or []:
                a = t["attributes"]
                tops = (((t.get("relationships") or {}).get("top_pools") or {}).get("data") or [])
                lpd = a.get("launchpad_details") or {}
                res, vol = _f(a.get("total_reserve_in_usd")), _f((a.get("volume_usd") or {}).get("h24"))
                out[a["address"]] = {"reserve_usd": res, "volume_24h_usd": vol,
                                     "graduated": bool(lpd.get("completed")),
                                     "top_pool": _mint({"data": tops[0]}) if tops else None,
                                     "fdv_usd": _f(a.get("fdv_usd"))}
    return out


def _alive(st, th):
    return st["reserve_usd"] >= th[0] and st["volume_24h_usd"] >= th[1]


def _cohort_stats(rows, states, th, meta=None):
    ev = [(r, states[r["mint"]]) for r in rows if r["mint"] in states]
    n, alive = len(ev), sum(1 for _, s in ev if _alive(s, th))
    res = [s["reserve_usd"] for _, s in ev]
    out = {"sampled": n, "alive": alive, "alive_pct": _pct(alive, n),
           "graduated_pct": _pct(sum(1 for _, s in ev if s["graduated"]), n),
           "median_reserve_usd": round(statistics.median(res), 2) if res else None,
           "not_found": len(rows) - n}
    if meta:
        out["index"] = meta
        if meta["rows_possible"] and meta["rows_returned"] < meta["rows_possible"]:
            out["warning"] = (f"megafilter returned {meta['rows_returned']} of {meta['rows_possible']} possible rows for this window. "
                              "Either few launches happened here or the index no longer lists inactive pools; "
                              "if the latter, alive % is overstated (survivorship bias).")
    return out


def _survivors(rows, states, cohort, th, k=5):
    s = []
    for r in rows:
        st = states.get(r["mint"])
        if st and _alive(st, th):
            pool = st["top_pool"] or r["launch_pool"]
            s.append({"name": r["name"], "symbol": r["symbol"], "mint": r["mint"], "pool": pool, "cohort": cohort,
                      "reserve_usd": round(st["reserve_usd"], 2), "volume_24h_usd": round(st["volume_24h_usd"], 2),
                      "graduated": st["graduated"], "launched_at": r["launched_at"], "link": gt_link(pool)})
    return sorted(s, key=lambda x: -x["reserve_usd"])[:k]


def decay_curve(rows, states, n=OHLCV_SAMPLE):
    """Median daily close / first daily open across a deterministic sample of
    30d-cohort tokens (deepest current pool), plus median daily volume."""
    pick = sorted((r for r in rows if r["mint"] in states), key=lambda r: r["mint"])
    if not pick or n <= 0:
        return None
    step = max(1, len(pick) // n)
    pick = pick[::step][:n]

    def one(r):
        pool = states[r["mint"]]["top_pool"] or r["launch_pool"]
        d = _get(f"/onchain/networks/solana/pools/{pool}/ohlcv/day", {"aggregate": 1, "limit": 35}, ttl=1800)
        lst = sorted((((d or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])
        return lst

    with ThreadPoolExecutor(len(pick)) as ex:
        series = [s for s in ex.map(one, pick) if s]
    if not series:
        return None
    days = max(len(s) for s in series)
    px, vol = [], []
    for d in range(days):
        p = [s[d][4] / s[0][1] for s in series if d < len(s) and s[0][1]]
        v = [s[d][5] for s in series if d < len(s)]
        px.append(round(statistics.median(p), 4) if p else None)
        vol.append(round(statistics.median(v), 2) if v else None)
    return {"pools": len(series), "price_index": px, "median_volume_usd": vol,
            "note": "day 0 = first daily candle of the deepest current pool (for graduated tokens that is the post-graduation pool)"}


# --- Follow-from-launch registry -----------------------------------------

def _registry():
    """Tokens this server has seen at launch (from earlier snapshots)."""
    reg = {}
    for line in storage.iter_lines(SNAP_FILE.name):
        try:
            s = json.loads(line)
        except ValueError:
            continue
        for r in s.get("newborns") or []:
            reg.setdefault(r["mint"], r)
    return reg


def tracked_cohorts(now, th):
    """Unbiased cohorts: tokens registered at birth by earlier snapshots, now
    aged into a cohort window. Empty until the snapshot loop has run 6+ days."""
    reg = _registry()
    out = {}
    buckets = {}
    for r in reg.values():
        t = _ts(r.get("launched_at") or "")
        if not t:
            continue
        age_h = (now - t) / 3600
        for c, (lo, hi) in COHORTS.items():
            if lo <= age_h <= hi:
                buckets.setdefault((r["launchpad"], c), []).append(r)
    todo = []
    for k, rows in buckets.items():
        random.Random(k[0] + k[1]).shuffle(rows)
        buckets[k] = rows[: max(1, TRACK_CAP // max(1, len(buckets)))]
        todo += buckets[k]
    states = token_state([r["mint"] for r in todo]) if todo else {}
    for (lp, c), rows in buckets.items():
        out.setdefault(lp, {})[c] = _cohort_stats(rows, states, th)
    return {"registered_tokens": len(reg), "by_launchpad": out}


# --- Main -----------------------------------------------------------------

def survival(persist=True, use_cache=True, min_reserve_usd=None, min_volume_usd=None):
    th = (MIN_RESERVE if min_reserve_usd is None else float(min_reserve_usd),
          MIN_VOL if min_volume_usd is None else float(min_volume_usd))
    custom = th != (MIN_RESERVE, MIN_VOL)
    persist = persist and not custom  # snapshots always use the configured definition
    hit = _RESULT.get(th)
    if use_cache and hit and time.time() - hit[0] < TTL:
        return hit[1]
    for k in _STATS:
        _STATS[k] = 0
    t0, now = time.time(), time.time()

    cats = launchpad_categories()

    def per_lp(lp):
        rows, states, cohorts, surv = {}, {}, {}, []
        metas = {}
        for c in COHORTS:
            rows[c], metas[c] = sample_cohort(lp, c)
        states = token_state([r["mint"] for c in rows for r in rows[c]])
        for c in COHORTS:
            cohorts[c] = _cohort_stats(rows[c], states, th, metas[c])
            surv += _survivors(rows[c], states, c, th)
        newborns = _megafilter(lp["dexes"], 1)
        all_res = [states[r["mint"]]["reserve_usd"] for c in rows for r in rows[c] if r["mint"] in states]
        return {"key": lp["key"], "name": lp["name"], "launch_dexes": lp["dexes"], "category": lp["category"],
                "tokens_sampled": sum(cohorts[c]["sampled"] for c in cohorts),
                "alive_7d_pct": cohorts["7d"]["alive_pct"], "alive_30d_pct": cohorts["30d"]["alive_pct"],
                "median_reserve_usd": round(statistics.median(all_res), 2) if all_res else None,
                "cohorts": cohorts,
                "top_survivors": sorted(surv, key=lambda x: -x["reserve_usd"])[:5],
                "decay_30d": decay_curve(rows["30d"], states),
                "category_leaders": category_leaders(lp["category"]),
                "newest_launches": [{**r, "launchpad": lp["key"], "link": gt_link(r["launch_pool"])} for r in newborns[:20]]}

    with ThreadPoolExecutor(len(LAUNCHPADS)) as ex:
        lps = list(ex.map(per_lp, LAUNCHPADS))

    newest_all = _megafilter([], 1)  # newest Solana pools on any DEX (context: where launches happen right now)
    tracked = tracked_cohorts(now, th)

    out = {
        "generated_at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
        "definition": {"alive": f"token total_reserve_in_usd >= {th[0]:g} AND token 24h volume >= {th[1]:g}",
                       "min_reserve_usd": th[0], "min_volume_24h_usd": th[1],
                       "cohorts_hours_since_pool_created": COHORTS, "strata_per_cohort": STRATA,
                       "unit": "token (reserve summed across all its pools, so graduates count)"},
        "launchpads": lps,
        "tracked_from_launch": tracked,
        "newest_solana_pools_any_dex": [{**r, "link": gt_link(r["launch_pool"])} for r in newest_all],
        "launchpad_categories": cats,
        "api": {"calls": _STATS["calls"], "cache_hits": _STATS["cached"], "http_4xx_or_errors": _STATS["errors"],
                "seconds": round(time.time() - t0, 1)},
        "limitations": [
            "Cohorts come from megafilter pool_created_hour_min/max on each launchpad's bonding-curve DEX. Only 20 pools per page, sorted newest-first, so each cohort is a stratified sample (one page per sub-window), not a census: pump.fun alone launches thousands of tokens a day.",
            "Older windows can come back thin (e.g. LaunchLab/Meteora DBC/Moonshot 30d). If GeckoTerminal stops listing inactive pools, the 30d alive % is overstated. Each cohort carries an index.rows_returned/rows_possible check and a warning.",
            "Some launch DEX ids return no pools in megafilter (boop-fun, letsbonk-fun for 30d, heaven, printr-v2); launchpads with 0 sampled are shown as no data, not 0%.",
            "/onchain/categories launchpad categories (Believe, Boop, LetsBonk, District) are small curated lists of graduated tokens, not launch feeds, so they are context (leaders), not cohorts. District Launchpad's pools are on Base, not Solana.",
            "Liquidity is today's value (CoinGecko has no historical reserve endpoint). Decay curves use daily OHLCV price and volume on a small sample, not reserve history.",
            "Graduated is not alive: many Meteora DBC / Bags tokens show launchpad_details.completed=true yet hold cents of liquidity (instant graduation, then drained).",
            "tracked_from_launch fixes the survivorship bias going forward: every snapshot registers the newest launches, and later runs re-check those exact tokens at 7d and 30d.",
        ],
    }
    if persist:
        storage.write_text(LATEST_FILE.name, json.dumps(out, indent=1, default=str))  # skipped if read-only
        record_snapshot(out)
    _RESULT[th] = (time.time(), out)
    return out


def _last_snapshot_ts():
    last = 0
    for line in storage.iter_lines(SNAP_FILE.name):
        try:
            last = max(last, json.loads(line).get("t", 0))
        except (ValueError, AttributeError):
            pass
    return last


def record_snapshot(result=None, force=False):
    """Append a compact run summary + the newborn registry to the jsonl."""
    if not force and time.time() - _last_snapshot_ts() < SNAP_MIN_SPACING_S:
        return {"skipped": "last graveyard snapshot < spacing", "file": str(SNAP_FILE.name)}
    if result is None:
        survival(persist=True, use_cache=False)  # survival() calls back here with its result
        return {"ok": True, "file": SNAP_FILE.name}
    snap = {"t": int(time.time()), "generated_at": result["generated_at"], "definition": result["definition"],
            "launchpads": {lp["key"]: {"tokens_sampled": lp["tokens_sampled"], "alive_7d_pct": lp["alive_7d_pct"],
                                       "alive_30d_pct": lp["alive_30d_pct"], "median_reserve_usd": lp["median_reserve_usd"],
                                       "cohorts": {c: {k: v for k, v in s.items() if k != "index"} for c, s in lp["cohorts"].items()}}
                           for lp in result["launchpads"]},
            "tracked_from_launch": result["tracked_from_launch"]["by_launchpad"],
            "newborns": [{k: r[k] for k in ("mint", "launchpad", "launched_at", "launch_pool", "symbol")}
                         for lp in result["launchpads"] for r in lp["newest_launches"]],
            "api_calls": result["api"]["calls"]}
    written = storage.append_line(SNAP_FILE.name, json.dumps(snap, default=str))
    if written is None:
        return {"ok": False, "skipped": "no writable data dir", "file": SNAP_FILE.name}
    return {"ok": True, "file": SNAP_FILE.name, "newborns_registered": len(snap["newborns"]),
            "ephemeral": written.parent != DATA_DIR}


def history():
    """Per-launchpad alive % over time from the snapshot file."""
    out = {}
    for line in storage.iter_lines(SNAP_FILE.name):
        try:
            s = json.loads(line)
        except ValueError:
            continue
        for k, v in (s.get("launchpads") or {}).items():
            out.setdefault(k, []).append({"t": s["t"], "alive_7d_pct": v.get("alive_7d_pct"), "alive_30d_pct": v.get("alive_30d_pct")})
    for pts in out.values():
        pts.sort(key=lambda x: x["t"])
    return out


def latest(min_reserve_usd=None, min_volume_usd=None):
    """The last saved run (data/graveyard_latest.json, or a newer /tmp copy) if it
    matches the requested alive definition; None otherwise (caller computes live)."""
    th = (MIN_RESERVE if min_reserve_usd in (None, "") else float(min_reserve_usd),
          MIN_VOL if min_volume_usd in (None, "") else float(min_volume_usd))
    p = storage.newest(LATEST_FILE.name)
    if p is None:
        return None
    try:
        out = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    d = out.get("definition") or {}
    if (d.get("min_reserve_usd"), d.get("min_volume_24h_usd")) != th:
        return None
    return {**out, "served_from": "snapshot file (add ?fresh=1 to recompute live)"}
