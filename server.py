"""Tiny HTTP server: JSON API + one static page. The CoinGecko key stays here.

Run:  cp .env.example .env  (add your key)  &&  python3 server.py
Open: http://localhost:8787
"""
import hmac
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def load_env(path=".env"):
    """Local convenience only; on Vercel/Fly the env comes from the host. Missing file is fine."""
    p = Path(__file__).with_name(path)
    try:
        text = p.read_text() if p.is_file() else ""
    except OSError:
        text = ""
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


load_env()
from longtail import core, funding, graveyard, percolator, storage  # noqa: E402  (needs env loaded first)

STATIC = Path(__file__).with_name("web")


def _json(code, body):
    if isinstance(body, dict):
        body = {**body, "attribution": "Data by CoinGecko API"}
    return code, json.dumps(body, default=str).encode(), "application/json"


def _cron_ok(headers):
    """Vercel Cron sends `Authorization: Bearer $CRON_SECRET`. No secret set = endpoint off."""
    secret = os.environ.get("CRON_SECRET")
    got = (headers.get("authorization") or "") if headers else ""
    return bool(secret) and hmac.compare_digest(got.encode(), f"Bearer {secret}".encode())


def route(path, query):
    """API routes. Returns (status, dict) or None when the path is not an API route."""
    q = query
    if path == "/api/board":
        return 200, core.funding_board()
    if path == "/api/scout":
        return 200, core.long_tail_scout(int(q.get("limit", 8)))
    if path == "/api/oracle-risk":
        oi = float(q["oi"]) if q.get("oi") else None
        return 200, core.oracle_risk(q["pool"], oi)
    if path == "/api/percolator":
        return 200, core.percolator_markets(q.get("risk", "1") != "0")
    if path == "/api/percolator/raw":
        return 200, core.percolator_markets_raw()
    if path == "/api/mainnet-reference":
        return 200, percolator.map_to_mainnet(q.get("symbol"), q.get("name"), q.get("mint"))
    if path == "/api/funding-history":
        assets = tuple(a.strip().upper() for a in q.get("assets", "SOL,BTC,ETH").split(",") if a.strip())
        th = float(q["threshold"]) if q.get("threshold") else None
        return 200, funding.funding_history(assets, int(q.get("hours", 48)), th)
    if path == "/api/graveyard":
        fresh = q.get("fresh") == "1"
        saved = None if fresh else graveyard.latest(q.get("min_reserve"), q.get("min_volume"))
        if saved is not None:  # fast path: last saved run (refreshed by the snapshot loop / cron)
            return 200, saved
        return 200, graveyard.survival(
            min_reserve_usd=q.get("min_reserve") or None, min_volume_usd=q.get("min_volume") or None,
            use_cache=not fresh)
    if path == "/api/graveyard/history":
        return 200, {"history": graveyard.history()}
    return None


def cron_snapshot(query):
    """One funding snapshot + (unless ?graveyard=0) one Graveyard run. On Vercel the
    files land in /tmp, which does not persist between invocations."""
    out = {"funding": funding.record_snapshot(force=True)}
    if query.get("graveyard", "1") != "0":
        r = graveyard.survival(persist=False, use_cache=False)
        storage.write_text(graveyard.LATEST_FILE.name, json.dumps(r, indent=1, default=str))
        out["graveyard"] = {**graveyard.record_snapshot(r, force=True), "api_calls": r["api"]["calls"],
                            "seconds": r["api"]["seconds"],
                            "alive": {lp["key"]: (lp["alive_7d_pct"], lp["alive_30d_pct"]) for lp in r["launchpads"]}}
    out["write_dir"] = "data" if storage.write_dir() == storage.DATA_DIR else "tmp (ephemeral)" if storage.write_dir() else None
    return out


def dispatch(raw_path, headers=None):
    """Shared by the local server and the Vercel function: (status, body bytes, content-type)."""
    u = urlparse(raw_path)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    path = u.path
    if path.rstrip("/") in ("/api/index", "/api/index.py") and q.get("__route"):  # Vercel rewrite fallback
        path = q.pop("__route")
    q.pop("__route", None)
    try:
        if path == "/api/cron/snapshot":
            if not _cron_ok(headers):
                return _json(401, {"error": "unauthorized"})
            return _json(200, cron_snapshot(q))
        r = route(path, q)
        if r is not None:
            return _json(*r)
        f = STATIC / ("index.html" if path in ("/", "") else path.lstrip("/"))
        if f.is_file() and STATIC in f.resolve().parents:
            ctype = "text/html" if f.suffix == ".html" else "application/javascript" if f.suffix == ".js" else "text/css"
            return 200, f.read_bytes(), ctype
        return _json(404, {"error": "not found"})
    except Exception as e:  # never echo env or headers
        traceback.print_exc()
        return _json(502, {"error": type(e).__name__, "detail": str(e)[:200]})


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        code, body, ctype = dispatch(self.path, self.headers)
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    port = int(os.environ.get("PORT", 8787))
    print(f"Long Tail Desk on http://localhost:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    main()
