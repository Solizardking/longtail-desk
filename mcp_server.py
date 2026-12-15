"""Minimal MCP server (stdio, JSON-RPC 2.0, no dependencies).

Claude Code:  claude mcp add longtail -- python3 /path/to/mcp_server.py
Tools: funding_board, funding_history, oracle_risk, long_tail_scout, percolator_markets, mainnet_reference, launchpad_survival
"""
import json
import sys

import server  # loads .env, imports core  # noqa: F401
from longtail import core, funding, graveyard, percolator

TOOLS = [
    {"name": "funding_board", "description": "Funding APR and basis vs spot for SOL/BTC/ETH across Solana onchain perps (Phoenix, Sunrise via Imperial) and CEX perps (CoinGecko /derivatives), with best carry pair and its risks.",
     "inputSchema": {"type": "object", "properties": {"assets": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "oracle_risk", "description": "Risk of using a Solana pool as a perp oracle: liquidity, capital to move price 5/10/25%, 7d hourly volatility, token security, suggested max leverage. Data: CoinGecko onchain.",
     "inputSchema": {"type": "object", "required": ["pool"], "properties": {"pool": {"type": "string"}, "open_interest_usd": {"type": "number"}}}},
    {"name": "long_tail_scout", "description": "Trending Solana pools (CoinGecko) scored as long-tail perp listing candidates.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "percolator_markets", "description": "Live Percolator perp markets (Solana devnet) from perps.lean.trading, each with its underlying read from devnet accounts and a 'mainnet reference pool (devnet market)': the deepest matching Solana mainnet pool on CoinGecko, with both addresses, a confidence level (high/declared/medium/none) and, when confident, oracle_risk on that mainnet pool. Reports 'no confident match' instead of guessing.",
     "inputSchema": {"type": "object", "properties": {"run_risk": {"type": "boolean", "description": "run oracle_risk on confident reference pools (default true)"}}}},
    {"name": "mainnet_reference", "description": "Map an asset (symbol/name and/or a devnet mint) to its deepest Solana mainnet pool via CoinGecko onchain endpoints, with confidence and candidates. No match is returned when ambiguous.",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}, "name": {"type": "string"}, "mint": {"type": "string"}}}},
    {"name": "funding_history", "description": "Phoenix (Solana) hourly funding for the last N hours (default 48, real history from the Phoenix public API) next to every CoinGecko /derivatives CEX perp with >$10M OI, all annualised. Spread alerts when |Phoenix APR - CEX APR| exceeds threshold_apr (default 10). CEX intervals are assumed and marked *; CEX history is only what this server has snapshotted.",
     "inputSchema": {"type": "object", "properties": {"assets": {"type": "array", "items": {"type": "string"}}, "hours": {"type": "integer"},
                                                      "threshold_apr": {"type": "number"}, "include_points": {"type": "boolean", "description": "include the hourly series (default false)"}}}},
    {"name": "launchpad_survival", "description": "Launchpad Graveyard: share of Solana launchpad tokens (Pump.fun, LetsBonk/Raydium LaunchLab, Meteora DBC, Bags, Moonshot, Boop) that still have real liquidity ~7d and ~30d after launch. Cohorts sampled from CoinGecko megafilter by launch DEX and pool age; liveness is token-level (reserve across all pools + 24h volume, via tokens/multi). Returns per launchpad: sampled, alive 7d %, alive 30d %, graduated %, median reserve, top survivors with GeckoTerminal links, and data-quality warnings.",
     "inputSchema": {"type": "object", "properties": {"min_reserve_usd": {"type": "number", "description": "alive threshold, default 10000"},
                                                      "min_volume_usd": {"type": "number", "description": "alive 24h volume threshold, default 1000"},
                                                      "include_details": {"type": "boolean", "description": "include newest launches, decay curves, categories (default false)"}}}},
]


def call(name, args):
    if name == "funding_board":
        return core.funding_board(tuple(args.get("assets") or ("SOL", "BTC", "ETH")))
    if name == "oracle_risk":
        return core.oracle_risk(args["pool"], args.get("open_interest_usd"))
    if name == "long_tail_scout":
        return core.long_tail_scout(int(args.get("limit", 8)))
    if name == "percolator_markets":
        return core.percolator_markets(bool(args.get("run_risk", True)))
    if name == "mainnet_reference":
        return percolator.map_to_mainnet(args.get("symbol"), args.get("name"), args.get("mint"))
    if name == "funding_history":
        r = funding.funding_history(tuple(a.upper() for a in (args.get("assets") or ("SOL", "BTC", "ETH"))),
                                    int(args.get("hours", 48)), args.get("threshold_apr"))
        if not args.get("include_points"):
            for v in r["assets"].values():
                v["phoenix"]["points"] = f"{len(v['phoenix']['points'])} hourly points omitted (include_points=true to get them)"
        return r
    if name == "launchpad_survival":
        r = graveyard.survival(min_reserve_usd=args.get("min_reserve_usd"), min_volume_usd=args.get("min_volume_usd"))
        if args.get("include_details"):
            return r
        return {"generated_at": r["generated_at"], "definition": r["definition"], "limitations": r["limitations"],
                "launchpads": [{k: lp[k] for k in ("name", "launch_dexes", "tokens_sampled", "alive_7d_pct", "alive_30d_pct",
                                                    "median_reserve_usd", "top_survivors")}
                               | {"cohorts": {c: {k: v for k, v in s.items() if k != "index"} for c, s in lp["cohorts"].items()}}
                               for lp in r["launchpads"]],
                "tracked_from_launch": r["tracked_from_launch"], "api_calls": r["api"]["calls"]}
    raise ValueError(f"unknown tool {name}")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, m = msg.get("id"), msg.get("method")
        if mid is None:
            continue  # notification
        try:
            if m == "initialize":
                res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                       "serverInfo": {"name": "longtail-perps-desk", "version": "0.2.0"}}
            elif m == "tools/list":
                res = {"tools": TOOLS}
            elif m == "tools/call":
                p = msg["params"]
                data = call(p["name"], p.get("arguments") or {})
                res = {"content": [{"type": "text", "text": json.dumps(data, default=str) + "\n\nData by CoinGecko API"}]}
            else:
                raise ValueError(f"unsupported method {m}")
            out = {"jsonrpc": "2.0", "id": mid, "result": res}
        except Exception as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": f"{type(e).__name__}: {str(e)[:200]}"}}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
