#!/usr/bin/env python3
"""Needle card must render balance-type providers (e.g. OpenRouter credits).

Regression: the needle card renderer only drew window/tally providers, so
OpenRouter showed its name with no usage line. Assert the balance branch
exists in the rendered page JS and that its output shape matches the
snapshot's balance dict ({label, remaining, total}).
"""
import importlib.util
import re
import sys
from pathlib import Path

from importlib.machinery import SourceFileLoader

MOD = Path.home() / "PinePort" / "pineports"


def load():
    loader = SourceFileLoader("pp", str(MOD))
    spec = importlib.util.spec_from_loader("pp", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def check(cond, label):
    print(("OK   " if cond else "FAIL ") + label)
    return cond


def main():
    pp = load()
    ok = True
    page = pp.PAGE

    # 1. The needle card renderer has a balance branch.
    ok &= check("if(p.balance)" in page,
                "needle renderer handles balance providers")

    # 2. It reads the snapshot's balance fields (label, remaining, total).
    ok &= check(bool(re.search(
        r"if\(p\.balance\)\{[\s\S]{0,300}?\.label", page)),
        "balance branch renders b.label")

    # 3. Remaining/total are formatted, not dropped.
    m = re.search(r"if\(p\.balance\)\{(.{0,400})", page, re.S)
    seg = m.group(1) if m else ""
    ok &= check(".remaining" in seg and ".total" in seg,
                "balance branch renders remaining and total")

    # 4. The API route still serves the raw needle snapshot (untouched path).
    src = loader_src = Path(MOD).read_text()
    ok &= check('"/api/addon/"' in src or "/api/addon/" in src,
                "addon needle API route present")

    # 5. Version consistency (VERSION file == module constant).
    ver_file = (Path(MOD).parent / "VERSION").read_text().strip()
    ok &= check(pp.VERSION == ver_file,
                f"VERSION file matches module constant ({ver_file})")

    print("ALL CHECKS PASSED" if ok else "CHECKS FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
