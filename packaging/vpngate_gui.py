"""Entry point used to package the desktop window as ``VPnGate.exe``.

Same thing as ``python -m vpngate ui``, with two adjustments for a frozen build:

* a windowed executable has no console, so ``sys.stdout``/``sys.stderr`` are
  ``None``; they are pointed at the null device before the package imports.
* the one-file bundle unpacks to a temp directory that is deleted on exit, and
  ``config.state_dir()`` normally lives next to the package. ``VPNGATE_HOME``
  pins cache, config, blacklist and logs to the folder holding the executable,
  which is this repository's ``.vpngate`` when the exe stays at the repo root.
  A ``VPNGATE_HOME`` already set in the environment still wins.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

if sys.stdout is None or sys.stderr is None:  # windowed build
    null = open(os.devnull, "w", encoding="utf-8", errors="replace")
    sys.stdout = sys.stdout or null
    sys.stderr = sys.stderr or null

if getattr(sys, "frozen", False):
    os.environ.setdefault(
        "VPNGATE_HOME",
        str(Path(sys.executable).resolve().parent / ".vpngate"),
    )
else:  # running from source: resolve the package from the repo root
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vpngate.__main__ import main  # noqa: E402

raise SystemExit(main(["ui"]))
