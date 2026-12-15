"""Minimal server-side CoinGecko Pro API client (stdlib only).

The API key is read from the COINGECKO_API_KEY environment variable and is
only ever sent in the x-cg-pro-api-key request header. It is never logged,
returned in a response, or shipped to the browser.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("COINGECKO_BASE", "https://pro-api.coingecko.com/api/v3")
_CACHE: dict = {}


def _key() -> str:
    k = os.environ.get("COINGECKO_API_KEY")
    if not k:
        raise RuntimeError("COINGECKO_API_KEY is not set (copy .env.example to .env)")
    return k


def get(path: str, params: dict | None = None, ttl: int = 30):
    """GET a CoinGecko endpoint with a small in-memory TTL cache."""
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    url = BASE + path + qs
    hit = _CACHE.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"x-cg-pro-api-key": _key(), "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = json.loads(r.read())
    _CACHE[url] = (time.time(), data)
    return data


# --- Endpoints used -------------------------------------------------------

def derivatives_page(page: int = 1):
    return get("/derivatives", {"include_tickers": "unexpired", "page": page}, ttl=120)


def derivatives(max_pages: int | None = None):
    """All /derivatives tickers. The endpoint returns 100 rows per page
    (about 39 pages on 13 Dec 2026), so page 1 alone misses most venues."""
    max_pages = max_pages or int(os.environ.get("CG_DERIV_MAX_PAGES", 45))
    hit = _CACHE.get("__deriv_all__")
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    rows, page, batch = [], 1, 8
    while page <= max_pages:
        pages = list(range(page, min(page + batch, max_pages + 1)))
        with ThreadPoolExecutor(len(pages)) as ex:
            res = list(ex.map(derivatives_page, pages))
        done = False
        for r in res:
            if not r:
                done = True
                break
            rows.extend(r)
        if done:
            break
        page += batch
    _CACHE["__deriv_all__"] = (time.time(), rows)
    return rows


def onchain_token_price(addresses: list[str]):
    return get(
        f"/onchain/simple/networks/solana/token_price/{','.join(addresses)}",
        {"include_24hr_price_change": "true", "include_total_reserve_in_usd": "true"},
        ttl=15,
    )


def simple_price(ids: list[str]):
    return get("/simple/price", {"ids": ",".join(ids), "vs_currencies": "usd", "include_24hr_change": "true"}, ttl=30)


def trending_pools(duration: str = "1h"):
    return get("/onchain/networks/solana/trending_pools", {"duration": duration}, ttl=60)


def pool(address: str):
    return get(f"/onchain/networks/solana/pools/{address}", {"include": "base_token,quote_token"}, ttl=30)


def pool_ohlcv(address: str, timeframe: str = "hour", limit: int = 168):
    return get(f"/onchain/networks/solana/pools/{address}/ohlcv/{timeframe}", {"aggregate": 1, "limit": limit}, ttl=120)


def token_info(address: str):
    return get(f"/onchain/networks/solana/tokens/{address}/info", ttl=300)


def get_or_none(path: str, params: dict | None = None, ttl: int = 300):
    """Like get(), but a 404 returns None (e.g. a devnet address on mainnet)."""
    try:
        return get(path, params, ttl)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def token(address: str):
    return get_or_none(f"/onchain/networks/solana/tokens/{address}", ttl=300)


def token_pools(address: str):
    return get("/onchain/networks/solana/tokens/{}/pools".format(address),
               {"include": "base_token,quote_token", "sort": "h24_volume_usd_liquidity_desc"}, ttl=300)


def search_pools(query: str, page: int = 1):
    return get("/onchain/search/pools", {"query": query, "network": "solana", "include": "base_token,quote_token", "page": page}, ttl=300)
