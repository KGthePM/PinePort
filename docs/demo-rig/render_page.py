#!/usr/bin/env python3
"""Render the PinePort page with a fake hostname for demo recording.

Usage: python3 render_page.py [fake-host]   (default: pinebox)
Writes /tmp/ppdemo/page.html (scratch dir), which stub.py serves.
"""
import importlib.machinery
import importlib.util
import pathlib
import sys

RIG = pathlib.Path(__file__).resolve().parent
REPO = RIG.parent.parent
SCRATCH = pathlib.Path("/tmp/ppdemo")
SCRATCH.mkdir(parents=True, exist_ok=True)

host = sys.argv[1] if len(sys.argv) > 1 else "pinebox"

loader = importlib.machinery.SourceFileLoader("pp", str(REPO / "pineports"))
spec = importlib.util.spec_from_loader("pp", loader)
assert spec is not None, "could not build module spec for pineports"
pp = importlib.util.module_from_spec(spec)
loader.exec_module(pp)

page = pp.PAGE.replace(pp.HOST, host)
assert page.count(pp.HOST) == 0, "real hostname still present after replace"

out = SCRATCH / "page.html"
out.write_text(page, encoding="utf-8")

# stub.py serves this; keep the repo copy as the source of truth
(SCRATCH / "fake-data.json").write_text(
    (RIG / "fake-data.json").read_text(encoding="utf-8"), encoding="utf-8")

print(f"rendered {len(page)} bytes -> {out} (host -> {host})")
