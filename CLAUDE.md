# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Versioning

Follow the required Semantic Versioning and pre-push rules in `AGENTS.md`. The root `VERSION` file is authoritative.

## What this is

PinePort (`pineports`, formerly `ports`) is a Python 3.11+ tool for Linux and Windows: it lists listening services (name, RSS, ports), kills them by port, and serves a PIN-gated HTTPS UI on `:6310`. The web server and PIN management require `cryptography>=50.0.2`; Windows data collection also requires `psutil` (`setproctitle` remains optional).

## Commands

```bash
./pineports                 # CLI table, sorted by RSS
./pineports kill <port>     # SIGTERM / docker stop whatever owns <port>
./pineports --web           # HTTPS-only web UI on 0.0.0.0:6310

# Tests are plain assert scripts (no pytest), run one at a time:
python3 test_easywins.py
python3 test_addon_path.py
python3 test_fleet.py       # hub mode; classes can run in parallel: test_fleet.py FleetHub

# Install / deploy: the systemd user service runs the installed copy, not the repo.
# install.sh is idempotent: copies to ~/.local/bin, restarts the service, keeps PIN.
./install.sh                # also: --reset-pin, --uninstall
```

Test caveats:
- Both tests load the script by **absolute path** `/home/kg/PinePort/pineports` via `SourceFileLoader` (it has no `.py` extension), so they test the repo copy.
- `test_easywins.py` calls the real `gather()` (shells out to `ss`) and **writes to the real `~/.config/pineports-seen.json`**.
- `test_addon_path.py` expects `needle` to be installed in `~/.local/bin`.
- `test_easywins.py` check 6 greps the source for literal strings (`class="badge">new`, `docker:(box,d)=>`, `ThreadingHTTPServer((`). Renaming those breaks the test.

## Architecture (`pineports`)

Everything — data collection, HTTP server, and the HTML/CSS/JS page — lives in one file.

- **Data collection**: `ss_out()` runs `sudo -n /usr/bin/ss -tulpn` and falls back to unprivileged `ss` (fewer pids visible). `gather()` parses that output, groups ports by pid, applies labels from `~/.config/pineports-labels.conf`, reads RSS from `/proc`, and returns one row per pid (no merging by name, so each kill button maps to exactly one process). Each row also carries `cmd` (from `/proc/<pid>/cmdline`, shown on hover) and `links`: TCP ports not bound to loopback, which the page renders as `http://<host>:<port>` links. `sys_stats()`/`cpu_pct()` read `/proc` on every poll; no background threads. The stats bar's network numbers work the same way: `net_rate()` diffs byte counters between polls, counting only the default-route interface (`default_iface()`) so lo/docker0/tailscale0 don't double-count, and `conns` is established TCP minus loopback-to-loopback (Windows: psutil, skipping loopback/vEthernet/Tailscale adapters).
- **Killing** (`kill_port`): first checks whether a Docker container publishes the port (`docker ps` + `inspect`) and `docker stop`s it; otherwise it SIGTERMs the pid, retrying with `sudo -n /usr/bin/kill` on PermissionError. The sudo calls rely on a narrow NOPASSWD sudoers rule that allows only `/usr/bin/ss -tulpn` and `/usr/bin/kill`. Keep the absolute binary paths so they keep matching that rule.
- **New-listener badge** (`badge_ports`): stores per-port first-seen timestamps in `~/.config/pineports-seen.json` behind `_seen_lock`, with atomic writes through a `.tmp` file. A port is badged for `NEW_WINDOW` (24h) unless it's labeled or `>= EPHEMERAL_MIN` (32768).
- **Web server**: `TLSThreadingHTTPServer` + `Handler`; port 6310 accepts TLS only. `ensure_tls_certificate()` maintains a persistent local P-256 CA and renewable server certificate under the platform config directory. Every route except `POST /api/login` goes through `check_auth` (cookie `ports_auth`, tokens in in-memory `SESSIONS`, so a restart means re-login). PIN files are Argon2id PHC records with random salts; a matching legacy SHA-256 record migrates after login. `try_login` throttles globally: after 5 wrong PINs, all logins are refused for 5 min. The cookie is `Secure; HttpOnly; SameSite=Lax`, and everything the page interpolates into HTML goes through `esc()`. Routes: `/`, `/api/services`, `/api/settings`, `/api/addon/<name>[?live=1]`, `POST /api/settings/startup`, `POST /api/settings/pin`, `POST /api/kill`. PIN changes require the current PIN and revoke all sessions; Windows startup operations delegate to fixed noninteractive actions in `windows/pineports.ps1`.
- **Hub mode**: a hub shows paired PCs ("members"); the browser only ever talks to the hub. Member side: `pair_start()`/`pair_finish()` hand a key to a hub that proves it knows a one-time code (HMAC over the member's CA fingerprint, so a middle machine fails). `pineports-hubs.json` keeps only key hashes. `check_hub_auth` runs before `check_auth`, and a hub key opens only `GET /api/services`, cached `GET /api/addon/<name>`, `POST /api/hubs/forget`, and `POST /api/kill` while that hub's `allow_kill` is `true` (`POST /api/hubs/kill`, PIN cookie; off by default and after pairing again). Keep it that way. Remote kills reply in JSON and go to `pineports-hub-log.json` (last 200). Hub side: `pineports-fleet.json` holds the keys and each member's pinned CA; `member_request()` sends the key only after the TLS pin holds. Reads share a 4 s cache (`member_read`), a refused key is retried once a minute (20 bad keys lock out that member's other hubs), and `MemberError.unsure` means a kill may have happened. Routes (PIN cookie): `GET /api/fleet`, `GET /api/fleet/<id>/services`, `GET /api/fleet/<id>/addon/<name>`, `POST /api/fleet/{add,remove,rename}`, `POST /api/fleet/<id>/kill`; on the member `GET /api/hubs`, `POST /api/hubs/remove`, `POST /api/pair/{start,cancel}`, and the public `POST /api/pair` (404 unless a window is open). The page side is one Settings section, `#connect`: `showStep()` shows one `[data-step]` at a time (choose, share, shared, add, added) and never says "hub" to the user. Member replies are untrusted: `cleanMember()` filters them before drawing. An unreadable hubs or fleet file reads as empty and is never overwritten.
- **Page**: `PAGE_TMPL` / `LOGIN_TMPL` are inline HTML strings. `__HOST__` is substituted once at import (`socket.gethostname()`); `__ADDONS__` is substituted per request with the JSON list of found add-ons. Themes use CSS vars. Keys starting with `_` in `THEMES` aren't colors: `_fx` sets `html[data-fx=...]`, which turns on an effect skin in `FX_CSS` (CSS only, e.g. `retro` → `crt`; the exceptions are `departures` → `flap`, where `refresh()` appends `.fl` overlay copies of the old/new contents to changed cells so they can animate as a split-flap, and `tetromino` → `tet`, where `refresh()` marks rows with a new pid `.drop` and inserts a self-removing `.clr` row where a pid vanished (line clear; its pixel font is the embedded `PIXEL_FONT`), and `saucer` → `ufo`, which reuses the same `.drop`/`.clr` hook (rows beam down; a vanished pid's `.clr` row gets a beam, a saucer and its name rising out, and it is removed when its inner `div` finishes animating), and `molten` → `wax`, which reuses it too (a vanished pid's row is engulfed in wax that melts and drips away), and `felt` → `felt`, which reuses it too (new rows are dealt in by a face-down card on `td:first-child::after`; a vanished pid's row turns face down and slides to the muck). `refresh()` also starts each new stats meter at the last poll's width so molten's CSS width transition can ooze it to the new %, and sets `--heat` (CPU %/100) on `<html>`, which sizes molten's wax blobs; `wasteland` → `rust`, `grid` → `neon`, `saucer` → `ufo` and `molten` → `wax` are the only skins with ambient animation: rust dims briefly every ~17s like a failing generator (opacity-only blackout layer on `html::after`), neon scrolls a 3D-transformed perspective floor on `html::before` under a static sky on `html::after`, ufo twinkles a star layer on `html::before` and flies a saucer across `html::after` every 40s, wax floats two transform-only blobs up and down on `html::before/::after`); `_bar` sets the `theme-color` meta (phone browser bar); `_dot` styles the picker swatch.
- **Dashboard preferences**: `pineports-ui.json` in the host config directory stores the shared theme and service visibility. `POST /api/settings/ui` merges edits and accepts browser-local imports only before the file exists. Other clients pick up changes via `/api/services`; both HTML pages get the saved theme on load. Collapsed sections are still browser-local.
- **Settings panel**: authenticated inline controls beside the theme picker change the PIN on both platforms and show the managed startup toggle only on Windows. PIN changes require the current PIN and invalidate all existing sessions. Keep it one line per setting: anything that needs room goes in a closed `<details name=settings>` (one open at a time) with its current value in `.now`; a simple on/off stays on its `.srow.line`. `openSettings()` folds everything except a pairing in progress.
- **Theme panel**: at 600px and below it is a two-row strip that swipes sideways, so the page stays visible while trying themes. `applyTheme()` corrects `scrollLeft` because skins change the type width.
- **Mobile first**: most users open the page on their phone (iOS Safari, Firefox, etc.) over Tailscale. Design skins for a ~390px viewport first and check them with real-length service names and many ports per row. Things that have bitten us: `overflow-wrap:anywhere` lets the table squeeze the name column until names split mid-word (use `break-word`); iOS fills the status bar with `<html>`'s solid `background-color` only; transforms on table cells misbehave on iOS, so animate overlays or pseudo-elements instead.

### Add-on system

An add-on is an external CLI that prints JSON. `_find_addons()` runs once at import and resolves each one with `_addon_cmd()`, which tries `shutil.which` first and then falls back to `~/.local/bin`. The fallback is needed because the boot-time systemd user manager has a minimal PATH. On Windows it also resolves Python add-ons on PATH and Needle's standard `%LOCALAPPDATA%\Needle\bin\needle.py` install as `[sys.executable, script]`. Found add-ons go into the `ADDONS` dict as `{cmd, cached args, live args, (cached, live) timeouts}`. The server runs `cmd` + `cached` by default and `cmd` + `live` when `?live=1` is set.

To add one:
1. Register it in `_find_addons()`.
2. Add a JS renderer to `CARD_RENDER` in `PAGE_TMPL`. Without one, the card falls back to a raw JSON dump.

Existing add-ons: `needle` (external repo KGthePM/Needle, AI usage), `pineports-docker` (in this repo, `docker stats --no-stream`), and `pineports-gpu` (in this repo, `nvidia-smi --query-gpu=... --format=csv,noheader,nounits`; resolves nvidia-smi via PATH then, on Windows only, System32 and the legacy NVSMI folder; missing nvidia-smi is a benign empty-list result — boxes without an NVIDIA GPU get a dim "no NVIDIA GPUs found" card, and only a present-but-failing nvidia-smi exits 1; JSON shape: `{"gpus": [{index, name, util, mem_used, mem_total, temp, power_draw, power_limit, fan}], "updated"}` with null for any reading nvidia-smi reports as N/A).

## Other files

- `ports-wrapper`: installed as `~/.local/bin/ports`, a muscle-memory alias that execs the installed `pineports`.
- `install.sh`: installer/updater/uninstaller (copies files, sets PIN via hidden prompt, enables the service + `loginctl enable-linger`) and copies itself to `~/.local/bin/pineports-uninstall`, which only uninstalls.
- `systemd/pineports.service`: user unit that runs the installer-managed virtual environment and `%h/.local/bin/pineports --web` (no hardcoded home dir).
- `start-pineports.cmd`, `open-pineports.cmd`, `stop-pineports.cmd`, `restart-pineports.cmd`, `settings-pineports.cmd`, `test-pineports.cmd`: double-clickable Windows wrappers around `windows/pineports.ps1`; runtime PID/logs live under `%APPDATA%\pineports`. Start/restart are background-only, open starts if needed and launches the dashboard, and settings manages current-user startup plus PIN changes.
- `config/`: example labels file and instructions for setting the PIN.
