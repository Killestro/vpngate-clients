"""Entry point for ``Uninstall VPnGate.exe``, the uninstaller in the install folder.

PyInstaller builds this small one-file exe next to ``VPnGate.exe``; Apps &
features starts it. It uninstalls the folder it was started from, so it still
works when the registry entry or the app itself has already gone missing.

Flags
  --yes     no confirmation dialog (used by QuietUninstallString)
  --purge   also delete settings and logs in %LOCALAPPDATA%\\VPnGate
"""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vpngate import setup  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    here = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else setup.install_root(machine=False)
    )
    purge = "--purge" in argv
    if "--yes" in argv:
        return setup.quiet_uninstall(target=here)
    return setup.confirm_uninstall(purge=purge, target=here)


if __name__ == "__main__":
    raise SystemExit(main())
