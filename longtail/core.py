"""Long Tail Desk (Perps Desk): funding/basis board + long-tail perp oracle risk.

Every number returned carries its source so the UI and the MCP tools can show
where it came from. Nothing here places an order.
"""
import json
import math
import statistics
import time
import urllib.request

from . import cg

PERPS_FEED = "https://perps.lean.trading/api/market"  # public read-only feed (Imperial / Phoenix / Sunrise / Percolator)
CG_IDS = {"SOL": "solana", "BTC": "bitcoin", "ETH": "ethereum"}
WSOL = "So11111111111111111111111111111111111111112"

# CoinGecko /derivatives returns funding_rate as a percent per funding interval
# without stating the interval. We assume 8h unless a venue is known to settle
# hourly; the assumption is shown next to every annualised number.
HOURLY_VENUES = ("hyperliquid", "dydx", "drift", "vertex", "aevo", "paradex")
MIN_CEX_OI_USD = 10_000_000


def _http_json(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"accept": "application/json"}), timeout=20) as r:
        return json.loads(r.read())


def solana_perps_feed():
    return _http_json(PERPS_FEED)


def _interval_h(market: str) -> int:
    m = market.lower()
    return 1 if any(v in m for v in HOURLY_VENUES) else 8


def funding_board(assets=("SOL", "BTC", "ETH")):
    feed = solana_perps_feed()
    deriv = cg.derivatives()
    spot = cg.simple_price([CG_IDS[a] for a in assets if a in CG_IDS])
    onchain = cg.onchain_token_price([WSOL])
    out = {"asof": int(time.time()), "assets": {}, "sources": {
        "solana_perps": PERPS_FEED,
        "cex_perps": "CoinGecko API /derivatives",
        "spot": "CoinGecko API /simple/price + /onchain/simple/networks/solana/token_price",
    }}
    marks = (feed.get("marks") or {}).get("marks_usd", {})
    fund = (feed.get("funding") or {}).get("funding", {})
    for a in assets:
        s = (spot.get(CG_IDS.get(a, ""), {}) or {}).get("usd")
        rows = []
        # Solana-native venues (onchain perps via Imperial aggregator)
        for venue, f in (fund.get(a) or {}).items():
            r = f.get("longFundingRatePerHourPercent")
            if r is None:
                continue
            px = marks.get(a)
            rows.append({
                "venue": f"{venue} (Solana)", "chain": "solana", "price": px,
                "funding_pct_per_h": r, "funding_apr_pct": r * 24 * 365,
                "basis_bps": ((px - s) / s * 1e4) if (px and s) else None,
                "open_interest_usd": None, "interval_h": 1, "interval_assumed": False,
                "source": f"perps.lean.trading ({f.get('source')})",
            })
        # Off-chain venues from CoinGecko
        for t in deriv:
            if (t.get("index_id") or "").upper() != a or t.get("contract_type") != "perpetual":
                continue
            oi = t.get("open_interest") or 0
            if oi < MIN_CEX_OI_USD or t.get("funding_rate") is None:
                continue
            ih = _interval_h(t["market"])
            fr = float(t["funding_rate"])
            px = float(t["price"]) if t.get("price") else None
            rows.append({
                "venue": t["market"], "chain": "cex", "symbol": t.get("symbol"), "price": px,
                "funding_pct_per_h": fr / ih, "funding_apr_pct": fr * (24 / ih) * 365,
                "basis_bps": ((px - s) / s * 1e4) if (px and s) else None,
                "open_interest_usd": oi, "interval_h": ih, "interval_assumed": True,
                "source": "CoinGecko API /derivatives",
            })
        rows.sort(key=lambda r: r["funding_apr_pct"])
        carry = None
        if len(rows) >= 2:
            lo, hi = rows[0], rows[-1]
            carry = {
                "long": lo["venue"], "short": hi["venue"],
                "gross_spread_apr_pct": hi["funding_apr_pct"] - lo["funding_apr_pct"],
                "risks": [
                    "funding resets every interval; this is a snapshot, not a forecast",
                    "CEX funding interval assumed 8h unless venue settles hourly",
                    "excludes fees, borrow, slippage and cross-venue margin/transfer risk",
                ],
            }
        sol_onchain = None
        if a == "SOL":
            tp = onchain.get("data", {}).get("attributes", {}).get("token_prices", {})
            sol_onchain = float(tp[WSOL]) if WSOL in tp else None
        out["assets"][a] = {"spot_usd": s, "spot_onchain_usd": sol_onchain, "venues": rows, "best_carry": carry}
    return out


def _vol_stats(ohlcv_list):
    # rows are [ts, o, h, l, c, v], newest first
    closes = [r[4] for r in reversed(ohlcv_list) if r[4]]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 12:
        return None
    sig = statistics.pstdev(rets)
    return {"hours": len(rets), "sigma_1h_pct": sig * 100, "max_abs_1h_move_pct": max(abs(x) for x in rets) * 100,
            "sigma_24h_pct": sig * math.sqrt(24) * 100}


def oracle_risk(pool_address: str, open_interest_usd: float | None = None, max_leverage_cap: float = 20.0):
    """How safe is a perp whose oracle is this Solana pool?"""
    p = cg.pool(pool_address)
    attrs = p["data"]["attributes"]
    reserve = float(attrs.get("reserve_in_usd") or 0)
    vol24 = float((attrs.get("volume_usd") or {}).get("h24") or 0)
    base_id = p["data"]["relationships"]["base_token"]["data"]["id"]  # "solana_<mint>"
    mint = base_id.split("_", 1)[1]
    info = cg.token_info(mint)["data"]["attributes"]
    ohl = cg.pool_ohlcv(pool_address)["data"]["attributes"]["ohlcv_list"]
    vs = _vol_stats(ohl)

    # Constant-product approximation: each side ~ reserve/2. Buying to lift the
    # price by p% needs ~ (reserve/2) * (sqrt(1+p) - 1) of quote.
    def cost_to_move(pct):
        return reserve / 2 * (math.sqrt(1 + pct / 100) - 1)

    move = {f"{k}%": round(cost_to_move(k), 2) for k in (5, 10, 25)}
    flags = []
    def _live(v):  # CoinGecko returns "yes"/"no" (older payloads: address or null)
        return v not in (None, "", "no", "renounced", False)
    if _live(info.get("mint_authority")):
        flags.append("mint authority still live")
    if _live(info.get("freeze_authority")):
        flags.append("freeze authority still live")
    if reserve < 100_000:
        flags.append("thin liquidity (< $100k reserve)")
    top10 = None
    h = info.get("holders") or {}
    dist = (h.get("distribution_percentage") or {})
    if dist.get("top_10") is not None:
        top10 = float(dist["top_10"])
        if top10 > 50:
            flags.append(f"top-10 holders own {top10:.0f}%")
    if open_interest_usd and open_interest_usd > move["10%"]:
        flags.append("open interest exceeds capital needed to move the oracle 10%: manipulation is profitable")

    lev = None
    if not vs:
        flags.append("under 12h of hourly candles: too new to size leverage")
    if vs:
        # Liquidation buffer must clear the worst observed hourly move and 4 sigma.
        buffer = max(vs["max_abs_1h_move_pct"], 4 * vs["sigma_1h_pct"]) / 100
        lev = round(min(max_leverage_cap, max(1.0, 1 / buffer / 1.5)), 1)

    return {
        "pool": pool_address, "name": attrs.get("name"), "dex": p["data"]["relationships"].get("dex", {}).get("data", {}).get("id"),
        "price_usd": float(attrs.get("base_token_price_usd") or 0), "reserve_usd": reserve, "volume_24h_usd": vol24,
        "pool_created_at": attrs.get("pool_created_at"),
        "token": {"mint": mint, "gt_score": info.get("gt_score"), "holders": h.get("count"), "top10_pct": top10,
                   "mint_authority": info.get("mint_authority"), "freeze_authority": info.get("freeze_authority")},
        "volatility": vs, "capital_to_move_usd": move, "suggested_max_leverage": lev, "flags": flags,
        "method": "x*y=k approximation, each side = reserve/2; leverage = 1 / (1.5 x max(worst 1h move, 4 sigma_1h)) over 7d hourly OHLCV",
        "sources": ["CoinGecko API /onchain/networks/solana/pools/{pool}", "/pools/{pool}/ohlcv/hour", "/tokens/{mint}/info"],
    }


def percolator_markets_raw():
    feed = solana_perps_feed()
    return feed.get("percolator_markets") or {}


def percolator_markets(run_risk: bool = True):
    """Percolator devnet markets, each mapped to a mainnet reference pool
    (explicit confidence; no match is reported rather than guessed)."""
    from . import percolator
    return percolator.mapped_markets(run_risk=run_risk)


def long_tail_scout(limit: int = 8):
    """Trending Solana pools scored as candidate long-tail perp listings."""
    tp = cg.trending_pools("1h")["data"][:limit]
    out = []
    for d in tp:
        a = d["attributes"]
        reserve = float(a.get("reserve_in_usd") or 0)
        out.append({
            "pool": a["address"], "name": a["name"], "reserve_usd": reserve,
            "volume_24h_usd": float((a.get("volume_usd") or {}).get("h24") or 0),
            "change_1h_pct": float((a.get("price_change_percentage") or {}).get("h1") or 0),
            "capital_to_move_10pct_usd": round(reserve / 2 * (math.sqrt(1.1) - 1), 2),
            "listable": reserve >= 250_000,
        })
    return {"source": "CoinGecko API /onchain/networks/solana/trending_pools", "pools": out}
