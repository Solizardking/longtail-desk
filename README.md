# Long Tail Desk

Read-only research desk for Solana's long tail, in two modules:

- **Perps Desk** (`/`): funding, basis and oracle risk for Solana perps, from blue chips down to the long tail.
- **Launchpad Graveyard** (`/graveyard.html`): how many Solana launchpad tokens still have real liquidity ~7 and ~30 days after launch.

Data by CoinGecko API. Built for the CoinGecko × Superteam hackathon, track Trading & Financial Markets.

![Perps Desk funding board](docs/screenshots/01-perps-desk-funding-board.png)

## Perps Desk

- **Funding & basis board**: SOL / BTC / ETH funding (annualised) and basis vs spot across Solana onchain perps (Phoenix, Sunrise via the Imperial aggregator) and every CEX perp CoinGecko tracks with >$10M OI. Shows the best gross carry pair and the risks next to it.
- **Oracle risk for long-tail perps**: paste any Solana pool. Get liquidity, the capital needed to move the price 5/10/25%, 7-day hourly volatility, token security (mint/freeze authority, holders, top-10 share, GT Score) and a suggested max leverage. Pass open interest and it flags when manipulating the oracle would pay.
- **Phoenix 48h funding vs CEX, with spread alerts**: real hourly Phoenix funding for the last 48h (Phoenix public API) for SOL, BTC and ETH, set against every CoinGecko-tracked CEX perp with >$10M OI, all annualised. Alerts when |Phoenix APR − CEX APR| exceeds a threshold you set (default 10% APR, `FUNDING_SPREAD_ALERT_APR` or `?threshold=`), per venue and against the OI-weighted CEX average.
- **Percolator devnet → mainnet reference pools**: the live Percolator perp markets run on Solana devnet, and their oracle pools 404 on CoinGecko. The desk reads each market's devnet accounts to identify the underlying, maps it to the deepest Solana mainnet pool on CoinGecko with an explicit confidence level, shows both addresses, and runs the oracle-risk check on the mainnet reference pool. When the match is ambiguous it says "no confident match" and lists the candidates instead of guessing.
- **Long-tail scout**: trending Solana pools scored as perp-listing candidates.
- **Launchpad Graveyard** (`/graveyard.html`): what share of Solana launchpad tokens (Pump.fun, LetsBonk/Raydium LaunchLab, Meteora DBC, Bags, Moonshot, Boop) still have real liquidity ~7 and ~30 days after launch, with top survivors and decay curves. See [Launchpad Graveyard](#launchpad-graveyard).
- **MCP server**: seven tools (`funding_board`, `funding_history`, `oracle_risk`, `long_tail_scout`, `percolator_markets`, `mainnet_reference`, `launchpad_survival`) for Claude Code / Cursor / any agent.

Read-only. Never places orders. Not financial advice.

## Setup & run

Python 3.10+, standard library only (no pip install needed).

```bash
cp .env.example .env              # add your CoinGecko Pro key (never commit .env)
python3 server.py                 # http://localhost:8787  ·  Graveyard: http://localhost:8787/graveyard.html

# history loops (run on the host so data accumulates; logs go to data/*.log, which is gitignored)
nohup python3 snapshot.py --every 900            > data/funding_snapshot.log   2>&1 &   # CEX + Phoenix funding snapshots
nohup python3 graveyard_snapshot.py --every 3600 > data/graveyard_snapshot.log 2>&1 &   # Graveyard runs + launch registry (~110 calls/run)

# MCP server (stdio) for Claude Code / Cursor / any agent
claude mcp add longtail -- python3 "$(pwd)/mcp_server.py"
```

Docker / Fly.io / Vercel: see [DEPLOY.md](DEPLOY.md).

### Vercel

The repo deploys to Vercel as-is: `api/index.py` is a Python serverless function that reuses `server.dispatch` (the same routing as the local server), `vercel.json` rewrites `/api/*` to it and serves `web/` as static files (`/`, `/graveyard.html`).

1. Import `Solizardking/longtail-desk` in Vercel (framework preset: Other; no build command needed).
2. Add the project env var `COINGECKO_API_KEY` (Production + Preview). It never goes in the repo.
3. Deploy.

On Vercel the snapshot loops do not run and the filesystem is read-only except `/tmp`: `/api/graveyard` serves the committed `data/graveyard_latest.json` (add `?fresh=1` to recompute live, 9–30 s), history reads the committed `data/*.jsonl` plus anything in `/tmp`, and snapshot writes go to `/tmp`, which does not persist. Optional cron endpoint: `/api/cron/snapshot` (needs `CRON_SECRET`), see DEPLOY.md.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `COINGECKO_API_KEY` | (required) | CoinGecko Pro key. Read server-side only, sent only in the `x-cg-pro-api-key` header |
| `COINGECKO_BASE` | `https://pro-api.coingecko.com/api/v3` | API base URL |
| `PORT` | `8787` | HTTP port |
| `FUNDING_SPREAD_ALERT_APR` | `10` | Phoenix vs CEX spread alert threshold (% APR) |
| `FUNDING_SNAPSHOT_MIN_SPACING_S` | `600` | Minimum gap between funding snapshots |
| `CG_DERIV_MAX_PAGES` | `45` | Max `/derivatives` pages read |
| `PHOENIX_API` | `https://perp-api.phoenix.trade` | Phoenix public API |
| `SOLANA_DEVNET_RPC` | `https://api.devnet.solana.com` | Devnet RPC for Percolator decoding |
| `GRAVEYARD_MIN_RESERVE_USD` / `GRAVEYARD_MIN_VOL_USD` | `10000` / `1000` | Graveyard "alive" thresholds |
| `GRAVEYARD_TTL` / `GRAVEYARD_SNAPSHOT_MIN_SPACING_S` | `600` / `600` | Graveyard cache and snapshot spacing |
| `CRON_SECRET` | (unset = cron endpoint off) | Bearer secret for `/api/cron/snapshot` (Vercel Cron sends it automatically) |
| `LONGTAIL_TMP_DIR` | `/tmp/longtail-data` | Fallback write dir when `data/` is read-only (always used on Vercel) |

### HTTP API

`/api/board`, `/api/funding-history?assets=SOL,BTC,ETH&hours=48&threshold=10`, `/api/percolator` (`?risk=0` skips risk checks), `/api/percolator/raw`, `/api/mainnet-reference?symbol=&name=&mint=`, `/api/oracle-risk?pool=&oi=`, `/api/scout`, `/api/graveyard?min_reserve=10000&min_volume=1000` (serves the last saved run when the thresholds match; `&fresh=1` recomputes live), `/api/graveyard/history`, `/api/cron/snapshot` (needs `Authorization: Bearer $CRON_SECRET`). Every JSON response carries `"attribution": "Data by CoinGecko API"`.

## Architecture

```
browser (web/index.html, web/graveyard.html)
   │  same-origin /api/* only: the browser never sees the key or calls CoinGecko
   ▼
server.py  (stdlib ThreadingHTTPServer, JSON API + static files)
   ├─ longtail/cg.py          CoinGecko client: env key, header auth, TTL cache, /derivatives pagination
   ├─ longtail/core.py        funding/basis board, oracle-risk model, long-tail scout
   ├─ longtail/funding.py     Phoenix 48h funding vs CEX, spread alerts, snapshot persistence
   ├─ longtail/percolator.py  devnet RPC decoding + devnet → mainnet reference mapping
   └─ longtail/graveyard.py   launchpad cohorts, liveness, survivors, decay, launch registry
mcp_server.py        stdio MCP server, 7 tools, same modules
snapshot.py          funding snapshot loop   → data/funding_snapshots.jsonl
graveyard_snapshot.py graveyard loop          → data/graveyard_snapshots.jsonl, data/graveyard_latest.json
```

External sources: CoinGecko Pro API (all market data), Phoenix public API (onchain funding history), perps.lean.trading public feed (Phoenix/Sunrise/Percolator market list), Solana devnet JSON-RPC (Percolator accounts).

## How CoinGecko API is used

| Feature | Endpoint |
|---|---|
| CEX perp funding, price, OI | `/derivatives?include_tickers=unexpired&page=N` (all pages: 100 rows per page, ~39 pages; page 1 alone misses most venues) |
| Spot reference | `/simple/price`, `/onchain/simple/networks/solana/token_price/{addr}` |
| Pool liquidity, volume, base token | `/onchain/networks/solana/pools/{pool}` |
| Volatility for leverage sizing | `/onchain/networks/solana/pools/{pool}/ohlcv/hour` |
| Token security & holders | `/onchain/networks/solana/tokens/{mint}/info` |
| Long-tail scout | `/onchain/networks/solana/trending_pools` |
| Graveyard (detail below) | `/onchain/pools/megafilter`, `/onchain/networks/solana/tokens/multi/{mints}`, `/onchain/categories`, `/onchain/categories/{id}/pools`, `/onchain/networks/solana/pools/{pool}/ohlcv/day`, `/onchain/networks/solana/dexes` |
| Devnet → mainnet mapping: same mint on mainnet? | `/onchain/networks/solana/tokens/{mint}` (404 = not on mainnet) |
| Devnet → mainnet mapping: same-symbol tokens | `/onchain/search/pools?query={symbol}&network=solana&include=base_token,quote_token` |
| Devnet → mainnet mapping: deepest pool | `/onchain/networks/solana/tokens/{mint}/pools` (sorted by reserve) |

The CEX side of the funding history uses `/derivatives` snapshots. CoinGecko has no funding-history endpoint, so the desk persists its own snapshots to `data/funding_snapshots.jsonl` (on each `/api/funding-history` call, at most every 10 min, or via `snapshot.py`). CEX history is only as long as the snapshots taken.

Data is attributed "Data by CoinGecko API" on every view, every JSON response and every MCP response. Key handling: see [Key hygiene](#key-hygiene).

## How Solana is used

- Onchain perp funding and marks from Phoenix and Sunrise (Solana perps), via the public perps.lean.trading feed.
- Onchain spot prices and pool state for Solana DEX pools (Raydium, Orca, Meteora, PumpSwap) through CoinGecko's onchain API.
- Phoenix (Solana perp DEX) hourly funding history and settlement interval from the public Phoenix Eternal API (`perp-api.phoenix.trade/v1/funding/{symbol}/rates`, `/v1/view/exchange/markets`).
- Percolator perp markets (Solana devnet, program `Anw121Fk3gKvUHXk938cY2xVb9Eq46WX3k15WESS49PA`) from the perps.lean.trading feed. For each market the desk reads devnet accounts over Solana JSON-RPC: it decodes the PumpSwap oracle pool (base/quote mint, vault reserves), reads the base mint's Token-2022 metadata (symbol, name), reads the slab's label for admin-oracle markets, and checks that the market's stored price matches the pool's reserves.
- Each devnet market is then mapped to a "mainnet reference pool (devnet market)" on Solana mainnet via CoinGecko, with a confidence level, and oracle risk is run on that mainnet pool.

### Mapping confidence

| Level | Rule |
|---|---|
| high | the devnet mint address also exists on mainnet |
| declared | you declared the mainnet mint in `percolator_refs.json` (see `percolator_refs.example.json`) |
| medium | exact symbol and name match, top token ≥ $250k reserve and ≥ 10× the next token with that symbol |
| none | anything else: "no confident match", candidates listed, no risk check run |

Current state (13 Dec 2026): both live Percolator markets map to **none**. The KFC/SOL market's devnet token has 17 same-symbol mainnet tokens, none above $3k reserve. The CLAWD-dev market uses an admin oracle with no pool, and its symbol matches 22 mainnet tokens. The desk reports this rather than picking one. Symbol search is conservative: it can miss a real token (e.g. a WIF search did not surface dogwifhat), which yields "none", never a wrong match.

## Launchpad Graveyard

![Graveyard survival chart](docs/screenshots/03-graveyard-survival-chart.png)

Follows Solana tokens from launch and shows what share still have real liquidity after ~7 and ~30 days, per launchpad. Page: `/graveyard.html` (linked from the desk). API: `/api/graveyard`. MCP: `launchpad_survival`.

**Alive** = the token's `total_reserve_in_usd` (summed across all its pools) ≥ **$10,000** AND its 24h volume ≥ **$1,000**. Change with `GRAVEYARD_MIN_RESERVE_USD` / `GRAVEYARD_MIN_VOL_USD`, `?min_reserve=&min_volume=`, or the MCP arguments. Liveness is token-level on purpose: a pump.fun token that graduates leaves its bonding-curve pool, so judging the launch pool would count every graduate as dead.

**Method.** Each launchpad maps to its launch (bonding-curve) DEX id on Solana: `pump-fun`; `raydium-launchlab` + `letsbonk-fun`; `meteora-dbc` (Believe and other DBC launchers); `bags-fm`; `moonshot` + `moonit`; `boop-fun`. Cohorts are pools created 144–192 h ago (~7d) and 672–768 h ago (~30d). Each window is cut into 4 sub-windows and up to 2 megafilter pages (20 pools each, newest first) are read per sub-window, so the sample spans the window. The base tokens are then checked 50 at a time with `tokens/multi`. A run is ~110 API calls (~10–30 s), cached 10 min; every run is appended to `data/graveyard_snapshots.jsonl` (at most every 10 min) and the last full result is in `data/graveyard_latest.json`.

| Step | Endpoint |
|---|---|
| Launchpad category discovery | `/onchain/categories?page=N` (filtered to launchpad categories) |
| Category leaders (context) | `/onchain/categories/{id}/pools?networks=solana&sort=h24_volume_usd_desc` |
| Launch DEX ids (read 14 Dec to choose the ids; hardcoded in `graveyard.py`) | `/onchain/networks/solana/dexes` |
| Cohort sampling | `/onchain/pools/megafilter?networks=solana&dexes={dex}&pool_created_hour_min=&pool_created_hour_max=&sort=pool_created_at_desc&page=N` |
| Newest launches (registered for follow-up) | `/onchain/pools/megafilter?networks=solana[&dexes=]&sort=pool_created_at_desc` |
| Token liveness, graduation, deepest pool | `/onchain/networks/solana/tokens/multi/{≤50 mints}?include=top_pools` (`total_reserve_in_usd`, `volume_usd.h24`, `launchpad_details`) |
| Decay curves (3 tokens per launchpad) | `/onchain/networks/solana/pools/{pool}/ohlcv/day` |

**Followed from launch.** Each snapshot registers the newest 20 launches per launchpad. Later runs re-check those exact tokens once they reach the 7d and 30d windows (`tracked_from_launch`). Run `graveyard_snapshot.py --every 3600` on the host so the cohort history grows; this part has no data until registered tokens are 6 days old.

**Limitations (found 14 Dec 2026).**
- It is a sample, not a census: megafilter returns 20 pools per page and pump.fun launches thousands a day.
- Older windows come back thin for some launchpads (30d: LaunchLab 15, Meteora DBC 7, Moonshot 2, Bags 0 of 160 possible rows, while pump.fun returns full pages). Either few launches happened there or GeckoTerminal no longer lists inactive pools; in the second case the 30d alive % is overstated (survivorship bias). Each cohort reports `index.rows_returned / rows_possible` and a warning. The follow-from-launch registry removes this bias going forward.
- `boop-fun` (and `heaven`, `printr-v2`) return no pools in megafilter, so Boop shows "no data", not 0%.
- `/onchain/categories` launchpad categories (Believe, Boop, LetsBonk, District) are small curated lists of graduated tokens, not launch feeds, so they are context only. District Launchpad's pools are on Base, not Solana.
- Liquidity is today's value: there is no historical reserve endpoint. Decay curves use daily OHLCV price and volume on a small sample.
- Graduated is not alive: many Meteora DBC / Bags tokens show `launchpad_details.completed = true` yet hold cents of liquidity (instant graduation, then drained).

## Built during the hackathon (from 1 Dec 2026)

Everything in this repo. It reads the existing public perps.lean.trading feed; the funding/basis comparison, oracle-risk model, scout and MCP server are new.

- 12 Dec: CoinGecko client, funding/basis board, oracle-risk model, long-tail scout, web UI, MCP server (4 tools).
- 13 Dec: Phoenix 48h funding history vs CEX with configurable spread alerts and persisted CEX snapshots; Percolator devnet → mainnet reference-pool mapping (devnet RPC decoding of PumpSwap pools, Token-2022 metadata and slab labels; confidence levels; oracle risk on the mainnet reference); full `/derivatives` pagination; MCP tools `funding_history` and `mainnet_reference`.
- 14 Dec: Launchpad Graveyard (`longtail/graveyard.py`, `/api/graveyard`, `web/graveyard.html`, MCP `launchpad_survival`, `graveyard_snapshot.py`).
- 15 Dec: "Long Tail Desk" framing, docs, screenshots, Dockerfile / fly.toml.

## Method notes

- CoinGecko's `funding_rate` is a percent per funding interval. We assume 8h, or 1h for venues known to settle hourly, and mark assumed intervals with `*`. An alert on a `*` row depends on that assumption (a venue that really settles every 4h would double its APR).
- Phoenix funding: `fundingRatePercentage` per hourly interval; the 1h interval is read from Phoenix's market config (`fundingIntervalSeconds`), not assumed. APR = rate × 8760.
- Spread = Phoenix APR − CEX APR. It excludes fees, borrow, slippage and cross-venue transfer risk.
- Percolator open interest is shown in raw collateral units: the devnet collateral has no USD price, so it is not converted.
- Capital to move price uses the constant-product approximation with each side = reserve/2: `reserve/2 * (sqrt(1+p) - 1)`.
- Suggested max leverage = `1 / (1.5 * max(worst 1h move, 4 x sigma_1h))` over 7 days of hourly candles, capped at 20x.

## Key hygiene

- The key lives only in `.env` locally (chmod 600, gitignored) or in the host's secret store (`fly secrets set COINGECKO_API_KEY=...`, or a Vercel project env var). `.vercelignore` keeps `.env` out of Vercel uploads. `.env.example` holds a placeholder.
- It is read from `COINGECKO_API_KEY` server-side and sent only in the `x-cg-pro-api-key` header, never in a URL, log line, error message or response.
- The browser only calls same-origin `/api/*`; it never talks to CoinGecko.
- Error responses carry the exception type and a short message only, never env or headers.
- Pre-push check (must print nothing): `git ls-files | xargs grep -lE "CG-[A-Za-z0-9]{10,}"`

## Screenshots

| | |
|---|---|
| ![Funding board](docs/screenshots/01-perps-desk-funding-board.png) Perps Desk: SOL funding & basis across Solana and CEX perps | ![Oracle risk](docs/screenshots/02-perps-desk-oracle-risk.png) Perps Desk: oracle-risk card for a long-tail Solana pool |
| ![Graveyard chart](docs/screenshots/03-graveyard-survival-chart.png) Graveyard: alive % by launchpad at ~7d / ~30d | ![Survivors](docs/screenshots/04-graveyard-survivors.png) Graveyard: top survivors, decay curves, limitations |

Captured 15 Dec 2026 from a local run. Values are live at capture time.

---

Read-only. Never places orders. Not financial advice. **Data by CoinGecko API.**
