#!/usr/bin/env python3
"""Serve the rendered fake page + scrubbed data for the demo recorder.

Run: python3 stub.py   (after render_page.py)
Serves /  -> /tmp/ppdemo/page.html   (with __ADDONS__ filled in)
Serves /api/services -> /tmp/ppdemo/fake-data.json
Everything else 404s so add-ons stay quiet.

python3 stub.py --fleet also serves a made-up "My PCs" strip: this PC, one more
that is online and one that is offline, plus the pairing controls in Settings.
"""
import json
import pathlib
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRATCH = pathlib.Path("/tmp/ppdemo")
PAGE = (SCRATCH / "page.html").read_text(encoding="utf-8").replace("__ADDONS__", "[]")
DATA = (SCRATCH / "fake-data.json").read_bytes()


STATS = json.loads(DATA)["stats"]
MEMBER_STATS = {**STATS, "cpu_pct": 78.2, "ram_pct": 91.4, "ram_used": 29.2,
                "ram_total": 32.0, "disk_pct": 66.0, "uptime": "2d 19h 4m"}
MEMBER, OFFLINE = "a41c9e02d7f3", "b52d0f13e8a4"
MEMBER_SERVICES = [
    {"name": "render-farm-coordinator", "process": "node", "pid": "4123", "rss": 231.0,
     "cmd": "node coordinator.mjs", "ports": [3000, 3001, 9229, 24678],
     "links": [3000, 3001], "kind": "user", "new": [3001, 24678]},
    {"name": "photo-library", "process": "gunicorn", "pid": "2210", "rss": 1904.5,
     "cmd": "gunicorn photos:app", "ports": [8001], "links": [8001], "kind": "user", "new": []},
    {"name": "avahi-daemon", "process": "avahi-daemon", "pid": "640", "rss": 6.1,
     "cmd": "avahi-daemon: running", "ports": [5353], "links": [5353], "kind": "user", "new": []},
]


HUBS = {"3f9c0a7e21bd": ["attic-hub", False],
        "9b1d44c0aa07": ["living-room-media-center-01", True]}
NEW_HUB = "5c2e8a90d1f4"
pairing_since = None      # a made-up hub uses the code 6 s after it is shown


def stamp(ago=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))


def fleet_reply(path):
    """-> (status, data) for the hub-mode routes, or None for any other path."""
    if path == "/api/fleet":
        card = {"local": False, "version": "0.0.0", "addons": [], "allow_kill": False,
                "new_ports": 0, "stats": None}
        return 200, {"pcs": [
            {**card, "id": "local", "name": "pinebox", "local": True, "status": "online",
             "last_seen": stamp(), "stats": STATS, "new_ports": 1, "allow_kill": True},
            {**card, "id": OFFLINE, "name": "office-nas-01", "host": "office-nas-01",
             "status": "offline", "last_seen": stamp(250)},
            {**card, "id": MEMBER, "name": "workshop-render-tower-02", "status": "online",
             "host": "render-tower", "last_seen": stamp(), "stats": MEMBER_STATS,
             "new_ports": 2, "allow_kill": True}]}
    if path == f"/api/fleet/{MEMBER}/services":
        return 200, {"services": MEMBER_SERVICES, "stats": MEMBER_STATS,
                     "total": sum(s["rss"] for s in MEMBER_SERVICES),
                     "hub": {"allow_kill": True, "version": "0.0.0", "addons": []}}
    if path == f"/api/fleet/{MEMBER}/kill":
        return 200, {"result": "sent SIGTERM to node (pid 4123) on :3000"}
    if path == f"/api/fleet/{OFFLINE}/services":
        return 502, {"error": "could not read office-nas-01", "kind": "offline"}
    global pairing_since
    if path == "/api/hubs":
        if pairing_since and time.time() - pairing_since > 6:
            pairing_since = None
            HUBS[NEW_HUB] = ["kitchen-tablet-pc", False]
        return 200, {"pairing": {"open": pairing_since is not None}, "hubs": [
            {"hub_id": hub_id, "name": name, "added": stamp(9000),
             "last_seen": stamp(4), "allow_kill": allow}
            for hub_id, (name, allow) in HUBS.items()]}
    if path == "/api/pair/start":
        pairing_since = time.time()
        HUBS.pop(NEW_HUB, None)
        return 200, {"code": "7KQ2-M9XD-4FPA", "expires_in": 600,
                     "addresses": ["100.64.0.12:6310", "192.168.1.20:6310"]}
    if path == "/api/hubs/kill":
        return 200, {"allow_kill": True}
    if path == "/api/pair/cancel":
        pairing_since = None
    if path == "/api/fleet/add":
        return 200, {"id": MEMBER, "name": "workshop-render-tower-02",
                     "address": "render-tower:6310"}
    if path in ("/api/pair/cancel", "/api/settings"):
        return 200, {}
    return None


class H(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/api/hubs/kill":
            asked = json.loads(body)
            HUBS[asked["hub_id"]][1] = asked["allow"]
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?")[0]
        fleet = fleet_reply(path) if "--fleet" in sys.argv else None
        if path in ("/", "/index.html"):
            body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            code = 200
        elif fleet:
            body, ctype, code = json.dumps(fleet[1]).encode(), "application/json", fleet[0]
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
