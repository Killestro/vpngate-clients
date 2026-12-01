"""Entry point for the packaged app: ``VPnGate.exe``.

PyInstaller points here; it resolves the package from the repository when run
from source (so the same file works as a dev launcher for "start with Windows")
and hands over to ``vpngate.desktop``, which sets up state paths, the local UI
server, the tray icon and the WebView2 window.
"""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vpngate.desktop import main  # noqa: E402

raise SystemExit(main(sys.argv[1:]))
