#!/usr/bin/env python3
"""Offline checks for the alpine Santa sleigh fly-across — RED first."""
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import re

root = Path(__file__).resolve().parent
script = root / "pineports"
loader = SourceFileLoader("pineports", str(script))
spec = importlib.util.spec_from_loader("pineports", loader)
pp = importlib.util.module_from_spec(spec)
loader.exec_module(pp)

fail = 0


def check(n, desc, fn):
    global fail
    try:
        fn()
        print(f"{n}. {desc} — OK")
    except AssertionError as e:
        print(f"{n}. {desc} — FAIL: {e}")
        fail += 1


src = script.read_text(encoding="utf-8")

# 1. snow skin carries an ::after sleigh element styled like the ufo ship
#    (fixed, pointer-events none, offscreen start, animation wired)
def t1():
    m = re.search(r"html\[data-fx=snow\]::after\{[^}]+\}", pp.FX_CSS)
    assert m, "no html[data-fx=snow]::after sleigh element"
    rule = m.group(0)
    assert "position:fixed" in rule, "sleigh not fixed"
    assert "pointer-events:none" in rule, "sleigh intercepts clicks"
    assert "animation:sleigh-fly" in rule, "sleigh not animated with sleigh-fly"
    assert "translateX(-" in rule, "sleigh has no offscreen start"
check(1, "sleigh pseudo-element fixed, click-through, offscreen start", t1)

# 2. keyframes are compositor-only (transform-only, no layout properties)
def t2():
    m = re.search(r"@keyframes sleigh-fly\{(.+?)\}\}\n", pp.FX_CSS, re.S)
    assert m, "no @keyframes sleigh-fly"
    body = m.group(1)
    for prop in ("width", "height", "left", "top", "margin", "opacity"):
        assert prop not in body, f"keyframes animate layout/opacity prop {prop}"
    assert body.count("transform") >= 3, "expected a bobbing multi-step path"
    assert "rotate" in body, "no gentle bank/rotate on the flight path"
check(2, "sleigh-fly keyframes are transform-only with a banked path", t2)

# 3. sleigh art is an inline SVG data URI (like ufo's --ship) and survives
#    Python's parser byte-for-byte (no octal-escape mangling)
def t3():
    assert re.search(r"--sleigh:url\(\"data:image/svg\+xml,", pp.FX_CSS), \
        "sleigh art must be an inline SVG data URI in --sleigh"
    m = re.search(r"--sleigh:(url\(\"data:image/svg\+xml,[^\"]+\"\))", pp.FX_CSS)
    assert m, "cannot extract --sleigh url"
    uri = m.group(1)
    assert "\\x" not in repr(uri), "escape mangling in --sleigh URI"
    assert "%3Csvg" in uri and "viewBox" in uri, "URI is not a complete SVG"
    assert uri.count("%23") >= 4, "raw '#' in SVG fills breaks the data URI"
check(3, "--sleigh SVG data URI parses cleanly (fills %-encoded)", t3)

# 10. the team LEADS: the sprite animates left-to-right (translateX to 100vw),
#     so the rightmost element leads. Dave's catch, twice over: deer must be
#     right of the sleigh, Santa at the sleigh's right (harness) end.
def t3b():
    m = re.search(r"--sleigh:(url\(\"data:image/svg\+xml,[^\"]+\"\))", pp.FX_CSS)
    assert m, "cannot extract --sleigh url"
    uri = m.group(1)
    santa_x = int(re.search(r"cx='(\d+)' cy='20' r='4'", uri).group(1))
    sack_x = int(re.search(r"x='(\d+)' y='20'", uri).group(1))
    lead_x = max(int(x) for x in re.findall(r"cx='(\d+)' cy='17' r='3'", uri))
    assert sack_x < santa_x, "gift sack must trail behind Santa"
    assert santa_x < lead_x, f"deer (x={lead_x}) must be RIGHT of Santa (x={santa_x}) on a rightward flight"
    flight = re.search(r"html\[data-fx=snow\]::after\{[^}]*?animation:sleigh-fly[^}]*", pp.FX_CSS)
    assert "translateX(-" in flight.group(0), "flight assumed left-to-right"
check(10, "deer lead on the rightward flight (right of Santa)", t3b)

# 4. sleigh paints ABOVE the page's glass panels: snow's body is
#    position:relative;z-index:2, so any z-index below that hides the
#    sleigh behind the translucent panel (caught by visual QA at z-index:1)
def t4():
    m = re.search(r"html\[data-fx=snow\]::after\{[^}]*?z-index:(-?\d+)", pp.FX_CSS)
    assert m, "sleigh has no z-index"
    z = int(m.group(1))
    assert z > 2, f"sleigh z-index {z} hides it behind body content (z-index:2)"
    assert "pointer-events:none" in pp.FX_CSS.split("data-fx=snow]::after")[1][:200], \
        "sleigh over content must stay click-through"
check(4, "sleigh flies over the glass panel but stays click-through", t4)

# 5. reduced motion: sleigh hidden entirely, not frozen mid-sky
def t5():
    rm = re.search(r"@media \(prefers-reduced-motion:reduce\)\{.*?\}\}", src, re.S)
    assert rm, "no reduced-motion block"
    assert "html[data-fx=snow]::after" in rm.group(0), \
        "sleigh not display:none'd under prefers-reduced-motion"
check(5, "prefers-reduced-motion hides the sleigh", t5)

# 6. mobile pass scales the sleigh down
def t6():
    blocks = re.findall(r"@media \(max-width:600px\)\{((?:[^{}]|\{[^{}]*\})*)\}", src)
    hit = [b for b in blocks if "data-fx=snow]::after" in b]
    assert hit, "no mobile rule for the sleigh"
    m = re.search(r"width:(\d+)px", hit[0])
    assert m and int(m.group(1)) < 96, "mobile sleigh not scaled down"
check(6, "max-width:600px mobile rules shrink the sleigh", t6)

# 7. the FX_CSS snow concept comment mentions the sleigh
def t7():
    comment = re.search(r"/\* Alpine:(.*?)\*/", pp.FX_CSS, re.S)
    assert comment, "no Alpine concept comment"
    assert "sleigh" in comment.group(1).lower(), "comment does not document the sleigh"
check(7, "Alpine concept comment documents the sleigh", t7)

# 8. skin reaches both rendered pages (pseudo-element rides FX_CSS, which is
#    injected into PAGE and LOGIN_PAGE alike — verify the injection happened)
def t8():
    assert "data-fx=snow]::after" in pp.PAGE, "sleigh missing from rendered PAGE"
    assert "data-fx=snow]::after" in pp.LOGIN_PAGE, "sleigh missing from LOGIN_PAGE"
check(8, "sleigh CSS present in rendered PAGE and LOGIN_PAGE", t8)

# 9. version is at or beyond the sleigh fix and consistent
def t9():
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    assert tuple(map(int, version.split("."))) >= (0, 14, 2), version
    assert pp.VERSION == version, "pp.VERSION != VERSION file"
    assert f"Version: {version}" in pp.PAGE, "footer version not updated"
check(9, "VERSION is at least the sleigh fix and consistent everywhere", t9)

print("ALL CHECKS PASSED" if fail == 0 else f"{fail} CHECK(S) FAILED")
raise SystemExit(1 if fail else 0)
