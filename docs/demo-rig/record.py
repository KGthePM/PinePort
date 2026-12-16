#!/usr/bin/env python3
"""Record the fake-data dashboard: 4 themed scenes + a spawn event.

Run: python3 record.py    (with stub.py already running)
Produces /tmp/ppdemo/frames/*.jpg + frames.tsv (name, offset-seconds).

Gotchas baked in here (each one cost a debugging session):
- Ack EVERY Page.screencastFrame, even duplicates, or the screencast stalls.
- Never ack inside call(); the recv loop would drop frame events while
  waiting for the ack response. Fire-and-forget acks via send() instead.
- Don't use Emulation.setVirtualTimePolicy pause — it freezes frame output.
- Chrome rejects websocket connections that send an Origin header:
  websocket-client needs suppress_origin=True.
- The services table renders in feed order; to make a spawned service
  appear in the visible viewport, unshift() it AND give it a high rss.
- __ADDONS__ is filled at serve time; serving the raw PAGE template
  throws ReferenceError and blanks the whole dashboard.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.request

import websocket  # websocket-client

DEBUG_PORT = 9777
PROFILE = "/tmp/ppdemo/chrome-profile"
THEMES = [("saucer", "ufo"), ("alpine", "snow"), ("grid", "neon"), ("molten", "wax")]
SCENE_SECONDS = 5

shutil.rmtree(PROFILE, ignore_errors=True)
chrome = subprocess.Popen([
    "google-chrome", "--headless=new", f"--remote-debugging-port={DEBUG_PORT}",
    f"--user-data-dir={PROFILE}", "--no-first-run", "--remote-allow-origins=*",
    "--disable-gpu", "--hide-scrollbars", "--window-size=390,844",
    "about:blank",
], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

try:
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/version")
            break
        except Exception:
            time.sleep(0.2)
    else:
        raise RuntimeError("chrome devtools endpoint never came up")

    targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json"))
    page = next(t for t in targets if t["type"] == "page")

    fake = json.load(open("/tmp/ppdemo/fake-data.json"))
    bootstrap = """
    (() => {
      const SERVICES = %s, STATS = %s, TOTAL = %s;
      window.__demo = {
        spawn(name, process, ports) {
          SERVICES.unshift({name, process,
            pid: String(30000 + Math.floor(Math.random() * 9999)),
            rss: 900, cmd: name + ' (demo)', ports,
            links: ports.slice(0, 1), kind: 'user', new: ports});
        },
      };
      const realFetch = window.fetch;
      window.fetch = (url, opts) => {
        if (String(url).includes('/api/services')) {
          const body = JSON.stringify({services: SERVICES, stats: STATS, total: TOTAL});
          return Promise.resolve(new Response(body,
            {headers: {'Content-Type': 'application/json'}}));
        }
        return realFetch(url, opts);
      };
    })();
    """ % (json.dumps(fake["services"]), json.dumps(fake["stats"]),
           json.dumps(fake["total"]))

    ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=10,
                                     max_size=None, suppress_origin=True)
    mid = [0]

    def send(method, **params):
        mid[0] += 1
        ws.send(json.dumps({"id": mid[0], "method": method, "params": params}))
        return mid[0]

    def call(method, **params):
        m = send(method, **params)
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == m:
                return msg

    def evaluate(expr):
        r = call("Runtime.evaluate", expression=expr, awaitPromise=True,
                 returnByValue=True)
        return r.get("result", {}).get("result", {}).get("value")

    call("Page.enable")
    call("Page.addScriptToEvaluateOnNewDocument", source=bootstrap)
    call("Emulation.setDeviceMetricsOverride", width=390, height=844,
         deviceScaleFactor=1, mobile=True)
    call("Page.navigate", url="http://127.0.0.1:8641/")
    time.sleep(3)
    assert evaluate("document.querySelectorAll('#t tbody tr').length") > 0, \
        "dashboard did not populate - check stub.py is running"

    # Schedule the whole timeline on the page's own clock so scene switches
    # cannot drift against the frame capture.
    evaluate("""
     applyTheme('saucer'); document.documentElement.dataset.fx='ufo';
     setTimeout(()=>{applyTheme('alpine');document.documentElement.dataset.fx='snow'},5000);
     setTimeout(()=>{applyTheme('grid');document.documentElement.dataset.fx='neon'},10000);
     setTimeout(()=>{applyTheme('molten');document.documentElement.dataset.fx='wax'},15000);
     setTimeout(()=>{__demo.spawn('demo-worker','python3',[9090]); refresh()},2000);
     'scheduled'""")

    frames, seen = [], set()
    total = SCENE_SECONDS * len(THEMES)
    deadline = time.time() + total + 1.0
    send("Page.startScreencast", format="jpeg", quality=80, everyNthFrame=1,
         maxWidth=390, maxHeight=844)

    while time.time() < deadline:
        ws.settimeout(0.5)
        try:
            msg = json.loads(ws.recv())
        except websocket.WebSocketTimeoutException:
            continue
        if "id" in msg:
            continue  # response to a fire-and-forget command
        if msg.get("method") == "Page.screencastFrame":
            p = msg["params"]
            send("Page.screencastFrameAck", sessionId=p["sessionId"])
            h = hashlib.md5(p["data"].encode()).hexdigest()
            if h not in seen:
                seen.add(h)
                frames.append((time.time(), p["data"]))

    send("Page.stopScreencast")
    ws.close()

    os.makedirs("/tmp/ppdemo/frames", exist_ok=True)
    for f in os.listdir("/tmp/ppdemo/frames"):
        os.remove(os.path.join("/tmp/ppdemo/frames", f))
    t0 = frames[0][0] if frames else 0.0
    with open("/tmp/ppdemo/frames.tsv", "w") as ts:
        for i, (t, data) in enumerate(frames):
            open(f"/tmp/ppdemo/frames/f{i:04d}.jpg", "wb").write(base64.b64decode(data))
            ts.write(f"f{i:04d}.jpg\t{t - t0:.3f}\n")
    print("captured", len(frames), "unique frames over", total, "s")
finally:
    chrome.terminate()
