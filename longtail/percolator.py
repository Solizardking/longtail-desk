"""Percolator devnet markets -> mainnet reference pools.

The live Percolator perp markets run on Solana devnet. Their oracle pools are
devnet accounts, so CoinGecko (mainnet data) 404s on them. This module:

1. reads each market from the perps.lean.trading feed,
2. reads the devnet accounts directly over devnet JSON-RPC (oracle pool,
   its vaults, the base mint and its token metadata, the slab's label),
3. identifies the underlying asset from what is onchain on devnet,
4. maps it to the deepest Solana *mainnet* pool on CoinGecko, with an explicit
   confidence level, and refuses to map when the match is ambiguous,
5. runs oracle_risk() on that mainnet reference pool.

Confidence levels (never guessed):
  high      - the devnet mint address also exists on mainnet (CoinGecko token 200)
  declared  - the operator declared the mainnet mint in percolator_refs.json
  medium    - exact symbol AND exact name match, the top token holds >= $250k
              reserve and >= 10x the reserve of the next same-symbol token
  none      - anything else; candidates are listed but no risk check is run
"""
import base64
import json
import os
import re
import urllib.request
from pathlib import Path

from . import cg

DEVNET_RPC = os.environ.get("SOLANA_DEVNET_RPC", "https://api.devnet.solana.com")
PUMP_AMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
WSOL = "So11111111111111111111111111111111111111112"
REFS_FILE = Path(__file__).resolve().parent.parent / "percolator_refs.json"
MEDIUM_MIN_RESERVE = 250_000
MEDIUM_DOMINANCE = 10.0
LABEL = "mainnet reference pool (devnet market)"

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58(b: bytes) -> str:
    n, s = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        s = _B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def _rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(DEVNET_RPC, data=body, headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read())
    if "error" in d:
        raise RuntimeError(f"devnet rpc {method}: {d['error']}")
    return d["result"]


def _account(addr, encoding="jsonParsed", length=None):
    cfg = {"encoding": encoding}
    if length:
        cfg["dataSlice"] = {"offset": 0, "length": length}
    return _rpc("getAccountInfo", [addr, cfg])["value"]


def _mint_meta(mint):
    """Symbol/name from Token-2022 metadata extension on devnet (if any)."""
    v = _account(mint)
    if not v:
        return None
    info = v["data"]["parsed"]["info"]
    meta = next((e["state"] for e in info.get("extensions", []) if e.get("extension") == "tokenMetadata"), None)
    return {"mint": mint, "program": v["data"].get("program"), "decimals": info.get("decimals"),
            "symbol": (meta or {}).get("symbol"), "name": (meta or {}).get("name"), "uri": (meta or {}).get("uri"),
            "mint_authority": info.get("mintAuthority"), "metadata_source": "token-2022 tokenMetadata (devnet)" if meta else None}


def _slab_label(slab):
    """Human label written into the slab account (e.g. 'CLAWD-dev admin oracle')."""
    v = _account(slab, "base64", 2048)
    if not v:
        return None
    raw = base64.b64decode(v["data"][0])
    strs = [s.decode() for s in re.findall(rb"[ -~]{6,}", raw) if s != b"TALOCREP"]
    return next((s for s in strs if re.search(r"[A-Za-z]{3}", s) and " " in s), None)


def _pump_pool(pool):
    """Decode a PumpSwap pool on devnet: base/quote mint and vault balances."""
    v = _account(pool, "base64")
    if not v or v["owner"] != PUMP_AMM:
        return {"pool": pool, "decoded": False, "owner": v and v["owner"]}
    b = base64.b64decode(v["data"][0])
    o = 8 + 1 + 2  # discriminator, bump, index
    keys = {}
    for k in ("creator", "base_mint", "quote_mint", "lp_mint", "base_vault", "quote_vault"):
        keys[k] = _b58(b[o:o + 32]); o += 32
    vaults = _rpc("getMultipleAccounts", [[keys["base_vault"], keys["quote_vault"]], {"encoding": "jsonParsed"}])["value"]
    amt = [x["data"]["parsed"]["info"]["tokenAmount"] for x in vaults]
    return {"pool": pool, "decoded": True, "dex": "pumpswap (devnet)", **keys,
            "base_reserve": float(amt[0]["uiAmountString"]), "quote_reserve": float(amt[1]["uiAmountString"]),
            "base_raw": int(amt[0]["amount"]), "quote_raw": int(amt[1]["amount"])}


def _declared():
    if REFS_FILE.exists():
        try:
            return json.loads(REFS_FILE.read_text()).get("declared", {})
        except Exception:
            return {}
    return {}


def _deepest_pool(mint):
    r = cg.token_pools(mint)
    pools = sorted(r.get("data", []), key=lambda d: -float(d["attributes"].get("reserve_in_usd") or 0))
    if not pools:
        return None
    a = pools[0]["attributes"]
    return {"pool": a["address"], "name": a["name"], "dex": pools[0]["relationships"]["dex"]["data"]["id"],
            "reserve_usd": float(a.get("reserve_in_usd") or 0), "pools_seen": len(pools)}


def map_to_mainnet(symbol=None, name=None, devnet_mint=None, key=None):
    """Find the mainnet Solana token + deepest pool for an asset. Never guesses."""
    out = {"symbol": symbol, "name": name, "devnet_mint": devnet_mint, "confidence": "none",
           "method": None, "mainnet_mint": None, "reference_pool": None, "candidates": [], "reason": None}
    # 1. same address on mainnet
    if devnet_mint:
        t = cg.token(devnet_mint)
        if t:
            out.update(confidence="high", method="devnet mint address exists on mainnet (CoinGecko /onchain/networks/solana/tokens/{mint})",
                       mainnet_mint=devnet_mint)
    # 2. operator declared
    if out["confidence"] == "none":
        d = _declared()
        m = d.get(key or "") or d.get(devnet_mint or "") or d.get((symbol or "").upper())
        if m:
            out.update(confidence="declared", method="operator-declared in percolator_refs.json", mainnet_mint=m)
    # 3. symbol search, strict
    if out["confidence"] == "none" and symbol:
        toks = {}
        for page in (1, 2):
            r = cg.search_pools(symbol, page)
            inc = {t["id"]: t["attributes"] for t in r.get("included", [])}
            for d in r.get("data", []):
                a, rl = d["attributes"], d["relationships"]
                for side in ("base_token", "quote_token"):
                    ta = inc.get(rl[side]["data"]["id"], {})
                    if (ta.get("symbol") or "").upper() == symbol.upper():
                        e = toks.setdefault(ta["address"], {"mint": ta["address"], "symbol": ta.get("symbol"), "name": ta.get("name"),
                                                             "reserve_usd": 0.0, "deepest_pool": None, "deepest_reserve": 0.0})
                        res = float(a.get("reserve_in_usd") or 0)
                        e["reserve_usd"] += res
                        if res > e["deepest_reserve"]:
                            e["deepest_reserve"], e["deepest_pool"] = res, a["address"]
            if len(r.get("data", [])) < 20:
                break
        ranked = sorted(toks.values(), key=lambda e: -e["reserve_usd"])
        out["candidates"] = [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in e.items()} for e in ranked[:5]]
        out["candidates_total"] = len(ranked)
        if ranked:
            top, second = ranked[0], (ranked[1]["reserve_usd"] if len(ranked) > 1 else 0.0)
            name_ok = bool(name) and (top["name"] or "").strip().lower() == name.strip().lower()
            dominant = top["reserve_usd"] >= MEDIUM_MIN_RESERVE and top["reserve_usd"] >= MEDIUM_DOMINANCE * max(second, 1.0)
            if name_ok and dominant:
                out.update(confidence="medium", method="exact symbol+name match on CoinGecko /onchain/search/pools; dominant by reserve",
                           mainnet_mint=top["mint"])
            else:
                why = []
                if not name_ok:
                    why.append(f"devnet name unknown, symbol-only match (top mainnet token is {top['name']!r})" if not name
                               else f"name mismatch (devnet {name!r} vs top mainnet {top['name']!r})")
                if top["reserve_usd"] < MEDIUM_MIN_RESERVE:
                    why.append(f"top same-symbol token holds only ${top['reserve_usd']:,.0f} reserve (< ${MEDIUM_MIN_RESERVE:,})")
                if top["reserve_usd"] < MEDIUM_DOMINANCE * max(second, 1.0):
                    why.append(f"not dominant: {len(ranked)} mainnet tokens use symbol {symbol!r}; next one holds ${second:,.0f}")
                out["reason"] = "no confident match: " + "; ".join(why)
        else:
            out["reason"] = f"no mainnet Solana pool found with a token whose symbol is exactly {symbol!r}"
    elif out["confidence"] == "none":
        out["reason"] = "no symbol, no declared mapping, and the devnet mint does not exist on mainnet"
    if out["mainnet_mint"]:
        out["reference_pool"] = _deepest_pool(out["mainnet_mint"])
        if not out["reference_pool"]:
            out["reason"] = "mainnet token found but CoinGecko lists no pools for it"
    return out


def mapped_markets(run_risk=True):
    from . import core  # local import to avoid a cycle
    feed = core.percolator_markets_raw()
    out = {"label": LABEL, "cluster": feed.get("cluster"), "program_id": feed.get("program_id"),
           "feed": core.PERPS_FEED, "devnet_rpc": DEVNET_RPC, "markets": [],
           "confidence_levels": {"high": "devnet mint exists on mainnet", "declared": "operator-declared mapping",
                                 "medium": f"exact symbol+name, >= ${MEDIUM_MIN_RESERVE:,} reserve, >= {MEDIUM_DOMINANCE:.0f}x next",
                                 "none": "ambiguous or missing; no risk check run"}}
    for m in feed.get("markets", []):
        row = {"slab": m["slab"], "oracle_kind": m.get("oracle"), "devnet_pool": m.get("pool"),
               "devnet_price_e6": m.get("price_e6"), "invert": m.get("invert"), "open_interest_raw": m.get("open_interest"),
               "collateral_mint_devnet": m.get("collateral_mint"), "max_leverage": m.get("max_leverage"), "tier": m.get("tier"),
               "paused": m.get("paused"), "underlying": None, "devnet_pool_state": None, "mapping": None,
               "reference_oracle_risk": None, "notes": []}
        try:
            row["slab_label"] = _slab_label(m["slab"])
        except Exception as e:
            row["slab_label"] = None
            row["notes"].append(f"slab read failed: {type(e).__name__}")
        sym = name = mint = None
        if m.get("pool"):
            try:
                ps = _pump_pool(m["pool"])
                row["devnet_pool_state"] = ps
                if ps.get("decoded"):
                    other = ps["base_mint"] if ps["quote_mint"] == WSOL else ps["quote_mint"]
                    meta = _mint_meta(other)
                    if meta:
                        sym, name, mint = meta["symbol"], meta["name"], other
                        row["underlying"] = {**meta, "source": "devnet oracle pool base mint"}
                    # Check the market's price against the pool's raw reserves
                    if ps["base_raw"] and ps["quote_raw"] and m.get("price_e6"):
                        raw = ps["quote_raw"] / ps["base_raw"]
                        implied = (1 / raw) if m.get("invert") else raw
                        row["devnet_price_check"] = {"implied_from_reserves": round(implied, 2), "market_price_e6": m["price_e6"],
                                                     "diff_pct": round((m["price_e6"] - implied) / implied * 100, 3),
                                                     "note": "price_e6 vs raw-unit reserve ratio of the devnet pool (inverted when invert=1)"}
                    if ps.get("quote_mint") == WSOL:
                        row["notes"].append(f"devnet oracle pool holds {ps['quote_reserve']:.6g} devnet SOL: on devnet the oracle can be moved with trivial capital (devnet SOL has no market value)")
            except Exception as e:
                row["notes"].append(f"devnet pool read failed: {type(e).__name__}: {str(e)[:120]}")
        elif row.get("slab_label"):
            lab = row["slab_label"]
            mm = re.match(r"([A-Za-z0-9]+)(?:-dev)?\b", lab)
            if mm:
                sym = mm.group(1).upper()
                row["underlying"] = {"symbol": sym, "name": None, "mint": None,
                                     "source": f"inferred from slab label {lab!r} (no oracle pool; admin-set price)"}
            row["notes"].append("admin oracle: price is set by the market admin, not read from a pool")
        if sym or mint:
            try:
                mp = map_to_mainnet(sym, name, mint, key=m["slab"])
            except Exception as e:
                mp = {"confidence": "none", "reason": f"mapping failed: {type(e).__name__}: {str(e)[:120]}"}
            row["mapping"] = mp
            rp = mp.get("reference_pool")
            if run_risk and rp and mp.get("confidence") in ("high", "declared", "medium"):
                try:
                    row["reference_oracle_risk"] = {"label": LABEL, "devnet_pool": m.get("pool"), "mainnet_pool": rp["pool"],
                                                    **core.oracle_risk(rp["pool"])}
                except Exception as e:
                    row["notes"].append(f"oracle_risk on reference pool failed: {type(e).__name__}")
        else:
            row["mapping"] = {"confidence": "none", "reason": "underlying asset could not be identified from devnet accounts"}
        row["open_interest_note"] = "raw collateral units (devnet collateral has no USD price), so OI is not converted to USD"
        out["markets"].append(row)
    out["summary"] = [{"slab": r["slab"], "underlying": (r["underlying"] or {}).get("symbol"),
                       "devnet_pool": r["devnet_pool"], "mainnet_reference_pool": ((r["mapping"] or {}).get("reference_pool") or {}).get("pool"),
                       "confidence": (r["mapping"] or {}).get("confidence"), "reason": (r["mapping"] or {}).get("reason")}
                      for r in out["markets"]]
    out["sources"] = ["perps.lean.trading/api/market (percolator_markets)", f"Solana devnet JSON-RPC {DEVNET_RPC}",
                      "CoinGecko API /onchain/networks/solana/tokens/{mint}", "/onchain/search/pools",
                      "/onchain/networks/solana/tokens/{mint}/pools", "oracle_risk endpoints"]
    return out
