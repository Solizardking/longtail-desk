# Long Tail Perps Desk: MVP plan (deadline Tue 15 Dec 2026 23:59 UTC / 6:59 PM ET)

Track: Trading & Financial Markets. Runner-up: AI Agents.

## Done (Sat 12 Dec, prototype)
- longtail/cg.py: server-side CoinGecko client (env key, header only, TTL cache)
- longtail/core.py: funding_board, oracle_risk, long_tail_scout, percolator_markets
- server.py (JSON API + web/index.html with attribution), mcp_server.py (stdio MCP, 4 tools)
- .env (chmod 600, gitignored), .env.example, .gitignore, README.md
- Tested live: /ping, /key (500 RPM, 500k credits), /derivatives, onchain token_price, trending_pools, pools/{pool}, ohlcv/hour, tokens/{mint}/info

## Sun 13 Dec
- DONE Funding history: Phoenix 48h hourly series from perp-api.phoenix.trade (SOL, BTC, ETH; interval read from market config) next to all CoinGecko /derivatives CEX perps >$10M OI; spread alerts (per venue + OI-weighted) at a configurable APR threshold; CEX snapshots persisted to data/funding_snapshots.jsonl (CoinGecko has no funding history) + snapshot.py loop
- DONE /derivatives pagination (was reading page 1 of ~39 only)
- DONE Percolator devnet → mainnet reference pool: devnet RPC decode of PumpSwap pool, Token-2022 metadata, slab label; confidence high/declared/medium/none; oracle_risk on mainnet reference; UI/API/MCP labelled "mainnet reference pool (devnet market)"
- RESULT: both live markets (KFC pumpswap, CLAWD-dev admin oracle) = no confident match today. To get a risk check on CLAWD, the owner can declare the real mainnet CLAWD mint in percolator_refs.json (only if true)
- TODO pool trades (/pools/{pool}/trades) for recent sell pressure
- TODO run snapshot.py on the deployed host so CEX history accumulates before the demo
- Add BTC/ETH spot onchain refs (cbBTC/wETH on Solana) for the onchain-vs-CEX basis
- Optional: megafilter (/onchain/pools/megafilter?networks=solana) for scout instead of trending only

## Mon 14 Dec
- DONE Launchpad Graveyard (CoinGecko "Launchpad survival study"): longtail/graveyard.py, /api/graveyard (+/history), web/graveyard.html (SVG bars, survivors, decay), MCP launchpad_survival, graveyard_snapshot.py loop, README section. ~110 calls/run, cached 10 min. Live result in data/graveyard_latest.json
- RESULT 14 Dec: near-total mortality at $10k reserve + $1k vol (pump.fun 0/160 at 7d and 0/160 at 30d). Older megafilter windows are thin for non-pump.fun launchpads (possible survivorship bias); flagged per cohort
- TODO run graveyard_snapshot.py --every 3600 on the deployed host so follow-from-launch cohorts exist by demo (7d needs 6 days: will not mature before 15 Dec; say so in the video)
- Wallet connect (Wallet Standard / Phantom) → /onchain/wallets/{addr}/balances?networks=solana → "cheapest venue to hedge my exposure" (Solana integration judges want)
- Deploy server (Fly.io or Cloudflare Worker proxy) with key as a secret; UI polish; screenshots
- Keep it read-only; paper only

## Tue 15 Dec (submit by ~3 PM ET, buffer before 6:59 PM ET)
- README final (setup, How CoinGecko is used, How Solana is used, 2–4 screenshots, what was built since 1 Dec)
- 3-min video, X post tagging @coingecko_api @superteam, submit form

## Key hygiene
- Key only in .env / host secret store; .env in .gitignore; browser never calls CoinGecko
- Before first push: `git ls-files | xargs grep -l "CG-"` must return nothing
