#!/usr/bin/env python3
"""Needle card must flag stale providers instead of showing old numbers.

Regression: when a provider's refresh fails, the fetcher keeps the last-good
data with ok=true + stale=true + an error message. The card renderer only
checked !p.ok, so a stale Claude provider rendered day-old percentages with
no warning — Kyle's phone showed 99%/84% that were ~37 hours old.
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

    # 1. The needle card renderer checks the stale flag at all.
    ok &= check("p.stale" in page,
                "needle renderer inspects p.stale")

    # 2. A stale provider's error message is rendered (why it's stale).
    m = re.search(r"p\.stale\?([\s\S]{0,300})", page)
    seg = m.group(1) if m else ""
    ok &= check(bool(seg) and ".error" in seg or "p.error" in seg,
                "stale branch surfaces the provider error")

    # 3. The stale warning is styled as an alert (kill color), not dim text.
    ok &= check(bool(re.search(r"p\.stale\?[\s\S]{0,200}--kill", page)),
                "stale warning uses the alert (kill) color")

    # 4. The stale check happens before the window percentages render, so old
    #    numbers never appear without the warning beside them.
    stale_pos = page.find("p.stale")
    win_pos = page.find("p.windows||[]")
    ok &= check(stale_pos != -1 and win_pos != -1 and stale_pos < win_pos,
                "stale check precedes window rendering")

    # 5. The !p.ok branch is untouched (hard failures still render).
    ok &= check("if(!p.ok)" in page,
                "hard-failure branch still present")

    # 6. Version consistency (VERSION file == module constant).
    ver_file = (Path(MOD).parent / "VERSION").read_text().strip()
    ok &= check(pp.VERSION == ver_file,
                f"VERSION file matches module constant ({ver_file})")

    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
