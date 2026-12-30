# PinePort demo rig

Regenerates `docs/pineport-demo.gif` and `docs/pineport-demo.mp4` using **only
fake data** — a fake hostname ("pinebox"), fictional services, and invented
stats — so the public demo never leaks the real host's name or listening ports.

The rig renders the real `pineports` page (so themes/animations are genuine)
but feeds it scrubbed JSON from `fake-data.json`.

## Usage

```bash
python3 render_page.py          # render the real page with a fake host
python3 stub.py &               # serve page + fake data on 127.0.0.1:8641
python3 record.py               # headless Chrome + CDP screencast -> frames
python3 assemble.py             # frames -> GIF + MP4 in /tmp/ppdemo
```

Then review the outputs and copy them into `docs/`:

```bash
cp /tmp/ppdemo/pineport-demo.gif /tmp/ppdemo/pineport-demo.mp4 ../
# scrub check before committing:
strings ../pineport-demo.mp4 | grep -ci "$(hostname)"   # must be 0
```

For screenshots of hub mode, `python3 stub.py --fleet` adds a "My PCs" strip with
three made-up PCs. Leave it off for the recording above.

Requirements: google-chrome, ffmpeg, `pip install websocket-client`.
Bash on Windows users: run this from WSL or a Linux box; the recorder drives
headless Chrome directly, so no display server is needed.

## What the recording shows

20 seconds, one scene per theme (saucer → alpine → grid → molten, 5s each).
At t=2s a `demo-worker` service spawns with a NEW badge so the new-service
drop/abduction animations are visible. Edit the `setTimeout` chain in
`record.py` to change the scene order or add scenes.

## Editing the fake data

`fake-data.json` mirrors the real `/api/services` payload shape. Keep service
names/ports fictional but plausible (postgres/5432-style). The spawned
`demo-worker` is defined inline in `record.py`'s bootstrap script.
