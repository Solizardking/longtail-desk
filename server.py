"""Tiny HTTP server: JSON API + one static page. The CoinGecko key stays here.

Run:  cp .env.example .env  (add your key)  &&  python3 server.py
Open: http://localhost:8787
"""
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def load_env(path=".env"):
    p = Path(__file__).with_name(path)
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
from longtail import core, funding, graveyard, percolator  # noqa: E402  (needs env loaded first)

STATIC = Path(__file__).with_name("web")


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, dict):
            body = {**body, "attribution": "Data by CoinGecko API"}
        b = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/api/board":
                return self._send(200, core.funding_board())
            if u.path == "/api/scout":
                return self._send(200, core.long_tail_scout(int(q.get("limit", 8))))
            if u.path == "/api/oracle-risk":
                oi = float(q["oi"]) if q.get("oi") else None
                return self._send(200, core.oracle_risk(q["pool"], oi))
            if u.path == "/api/percolator":
                return self._send(200, core.percolator_markets(q.get("risk", "1") != "0"))
            if u.path == "/api/percolator/raw":
                return self._send(200, core.percolator_markets_raw())
            if u.path == "/api/mainnet-reference":
                return self._send(200, percolator.map_to_mainnet(q.get("symbol"), q.get("name"), q.get("mint")))
            if u.path == "/api/funding-history":
                assets = tuple(a.strip().upper() for a in q.get("assets", "SOL,BTC,ETH").split(",") if a.strip())
                th = float(q["threshold"]) if q.get("threshold") else None
                return self._send(200, funding.funding_history(assets, int(q.get("hours", 48)), th))
            if u.path == "/api/graveyard":
                return self._send(200, graveyard.survival(
                    min_reserve_usd=q.get("min_reserve"), min_volume_usd=q.get("min_volume"),
                    use_cache=q.get("fresh") != "1"))
            if u.path == "/api/graveyard/history":
                return self._send(200, {"history": graveyard.history()})
            f = STATIC / ("index.html" if u.path in ("/", "") else u.path.lstrip("/"))
            if f.is_file() and STATIC in f.resolve().parents:
                ctype = "text/html" if f.suffix == ".html" else "application/javascript" if f.suffix == ".js" else "text/css"
                return self._send(200, f.read_bytes(), ctype)
            return self._send(404, {"error": "not found"})
        except Exception as e:  # never echo env or headers
            traceback.print_exc()
            return self._send(502, {"error": type(e).__name__, "detail": str(e)[:200]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8787))
    print(f"Long Tail Desk on http://localhost:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
