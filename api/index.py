"""Vercel Python serverless entry point. Every /api/* request is rewritten here
(see vercel.json) and handled by server.dispatch, the same routing the local
ThreadingHTTPServer uses. COINGECKO_API_KEY comes from the Vercel project env.
"""
import os
import sys
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import dispatch  # noqa: E402  (importing server does not start it)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code, body, ctype = dispatch(self.path, self.headers)
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        code, _, ctype = dispatch(self.path, self.headers)
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.end_headers()

    def log_message(self, *a):
        pass
