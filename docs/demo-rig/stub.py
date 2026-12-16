#!/usr/bin/env python3
"""Serve the rendered fake page + scrubbed data for the demo recorder.

Run: python3 stub.py   (after render_page.py)
Serves /  -> /tmp/ppdemo/page.html   (with __ADDONS__ filled in)
Serves /api/services -> /tmp/ppdemo/fake-data.json
Everything else 404s so add-ons stay quiet.
"""
import json
import pathlib
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRATCH = pathlib.Path("/tmp/ppdemo")
PAGE = (SCRATCH / "page.html").read_text(encoding="utf-8").replace("__ADDONS__", "[]")
DATA = (SCRATCH / "fake-data.json").read_bytes()


class H(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            code = 200
        elif path == "/api/services":
            body, ctype, code = DATA, "application/json", 200
        else:
            body, ctype, code = b"{}", "application/json", 404
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8641), H).serve_forever()
