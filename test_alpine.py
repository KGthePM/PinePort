#!/usr/bin/env python3
"""Offline checks for the alpine (ski village) theme — RED first."""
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

# 1. alpine theme registered with a full palette + fx + swatch
def t1():
    m = re.search(r"alpine:\{[^}]+\}", pp.THEMES_JS)
    assert m, "no alpine entry in THEMES_JS"
    entry = m.group(0)
    for key in ("bg", "fg", "dim", "line", "accent", "kill", "killbg",
                "barbg", "warn", "warnbg", "_fx", "_dot"):
        assert f"{key}:" in entry, f"alpine missing {key}"
    assert "_fx:'snow'" in entry, "alpine must use the snow skin"
check(1, "alpine theme registered with full palette, _fx:'snow', _dot", t1)

# 2. every other theme's key set matches alpine's color keys (palette parity)
def t2():
    themes = re.findall(r"(\w+):\{([^}]+)\}", pp.THEMES_JS.split("const THEMES={")[1])
    palette = set(re.findall(r"(\w+):'[^']*'", dict(themes)["midnight"]))
    alp = dict(themes)["alpine"]
    alp_keys = set(re.findall(r"(\w+):'[^']*'", alp))
    missing = palette - alp_keys
    assert not missing, f"alpine missing palette keys: {missing}"
check(2, "alpine palette covers every token midnight has", t2)

# 3. snow skin CSS exists and is wired into the page
def t3():
    assert "html[data-fx=snow]" in pp.FX_CSS, "snow skin missing from FX_CSS"
    assert "__FX__" not in pp.PAGE or pp.PAGE.count("data-fx=snow") >= 1
    assert "data-fx=snow" in pp.PAGE, "snow skin not in rendered PAGE"
check(3, "snow FX skin present in FX_CSS and rendered PAGE", t3)

# 4. falling-snow animation is layered parallax (3+ drift layers)
def t4():
    layers = re.findall(r"html\[data-fx=snow\] \.flakes i:nth-child\(\d\)\{animation:snow-fall [^}]*\}", pp.FX_CSS)
    assert len(layers) >= 3, f"expected 3+ parallax layers, got {len(layers)}"
    assert "@keyframes snow-fall" in pp.FX_CSS
    assert "@keyframes snow-sway" in pp.FX_CSS
check(4, "falling snow: 3+ parallax layers with fall + sway keyframes", t4)

# 5. mountain silhouette skyline painted on the page background
def t5():
    assert re.search(r"html\[data-fx=snow\][^{]*body[^{]*::?(?:after|before)", pp.FX_CSS) \
        or re.search(r"html\[data-fx=snow\]\s*(?:::|\s)?:{1,2}(?:before|after)", pp.FX_CSS), \
        "no mountain layer on html/body pseudo-elements"
    assert "polygon(" in pp.FX_CSS, "no mountain polygon() clip-path"
check(5, "mountain-village silhouette via clip-path polygons", t5)

# 6. reduced-motion: snowfall and swoosh disabled, scene stays visible
def t6():
    rm = re.search(r"@media \(prefers-reduced-motion:reduce\)\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", src)
    assert rm, "no reduced-motion block"
    block = rm.group(0)
    assert "data-fx=snow" in block, "snow not covered by reduced-motion"
    assert "snow-fall" in block or "animation:none" in block
check(6, "prefers-reduced-motion covers the snow skin", t6)

# 7. mobile pass: narrow-viewport rules exist
def t7():
    blocks = re.findall(r"@media \(max-width:600px\)\{((?:[^{}]|\{[^{}]*\})*)\}", src)
    assert any("data-fx=snow" in b for b in blocks), "no mobile rules for snow skin"
check(7, "max-width:600px mobile rules for snow skin", t7)

# 8. login/pin page keeps the scene (themes + fx injected there too)
def t8():
    assert "data-fx=snow" in pp.LOGIN_PAGE, "snow skin missing from LOGIN_PAGE"
check(8, "LOGIN_PAGE carries the snow skin", t8)

# 9. kill button + NEW badge get ski-village voice
def t9():
    assert re.search(r"alpine:\{[^}]*_killLabel:'CLOSE LIFT'", pp.THEMES_JS)
    assert "html[data-fx=snow] button[data-p]::after{content:var(--kill-label)" in pp.FX_CSS
    assert "setProperty('--kill-label',JSON.stringify(killLabel))" in pp.PAGE
    assert "querySelector('#kill-label').textContent=killLabel" in pp.PAGE
    assert "html[data-fx=snow] .badge" in pp.FX_CSS, "badge not skinned"
check(9, "kill relabeled + badge skinned", t9)

# 10. version is at or beyond the Alpine release and consistent
def t10():
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    assert tuple(map(int, version.split("."))) >= (0, 12, 0), version
    assert pp.VERSION == version, "pp.VERSION != VERSION file"
    assert f"Version: {version}" in pp.PAGE, "footer version not updated"
check(10, "VERSION is at least the Alpine release and consistent everywhere", t10)

# 11. terrain layers sit BEHIND in-flow content (fixed divs with >=0 z-index
#     paint over static content, hiding bottom sections when scrolled)
def t11():
    for cls, zmax in (("ridge", 0), ("peak", 0), ("trails", 0),
                      ("village", 0), ("lodges", 0)):
        m = re.search(rf"html\[data-fx=snow\] \.{cls}\{{[^}}]*?z-index:(-?\d+)", pp.FX_CSS)
        assert m, f".{cls} has no z-index"
        assert int(m.group(1)) < 0, f".{cls} z-index:{m.group(1)} paints over content"
    zs = [int(re.search(rf"html\[data-fx=snow\] \.{c}\{{[^}}]*?z-index:(-?\d+)", pp.FX_CSS).group(1))
          for c in ("ridge", "peak", "trails", "village", "lodges")]
    assert zs == sorted(zs), f"back-to-front order broken: {zs}"
check(11, "terrain layers use negative z-index so content stays readable", t11)

print("ALL CHECKS PASSED" if fail == 0 else f"{fail} CHECK(S) FAILED")
raise SystemExit(1 if fail else 0)
