"""Build the distributables: ``dist/VPnGate/`` and ``VPnGate-Setup-<version>.exe``.

    py -3 -m venv .vpngate/build-venv
    .vpngate/build-venv/Scripts/python.exe -m pip install pyinstaller pywebview pythonnet
    .vpngate/build-venv/Scripts/python.exe packaging/build_exe.py

Outputs (gitignored):

* ``dist/VPnGate/VPnGate.exe`` - the app itself, one folder, windowed, with the
  web assets, the icons and the WebView2 shim bundled. One folder (not one file)
  because the app starts from a tray icon and a self-extracting bundle would add
  a second of unpacking on every launch;
* ``Uninstall VPnGate.exe`` - the uninstaller that lives in the install folder
  and is what Apps & features runs;
* ``VPnGate-Setup-<version>.exe`` - the installer, a single file that carries
  the folder above and installs it machine-wide or per user.

PyInstaller is build tooling only; the runtime stays stdlib plus pywebview.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
WORK = ROOT / ".vpngate" / "build"

sys.path.insert(0, str(ROOT))
from vpngate import __version__  # noqa: E402

VERSION_FILE = WORK / "version_info.txt"

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({a}, {b}, {c}, 0),
    prodvers=({a}, {b}, {c}, 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'VPnGate'),
        StringStruct('FileDescription', '{description}'),
        StringStruct('FileVersion', '{v}'),
        StringStruct('InternalName', '{internal}'),
        StringStruct('OriginalFilename', '{original}'),
        StringStruct('ProductName', 'VPnGate'),
        StringStruct('ProductVersion', '{v}'),
        StringStruct('LegalCopyright', 'Free software; VPNGate relays are run by volunteers.')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def write_version_file(
    name: str = "VPnGate.exe", description: str = "VPnGate VPN client"
) -> Path:
    parts = [int(piece) for piece in __version__.split(".") if piece.isdigit()][:3]
    while len(parts) < 3:
        parts.append(0)
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / f"version_{Path(name).stem.replace(' ', '_')}.txt"
    path.write_text(
        VERSION_INFO.format(
            a=parts[0], b=parts[1], c=parts[2], v=__version__,
            description=description, original=name, internal=Path(name).stem,
        ),
        encoding="utf-8",
    )
    return path


def require_deps() -> bool:
    missing = []
    for module in ("PyInstaller", "webview", "clr_loader"):
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    if missing:
        print(
            "missing build dependencies: " + ", ".join(missing) + "\n"
            "  py -3 -m venv .vpngate/build-venv\n"
            "  .vpngate/build-venv/Scripts/python.exe -m pip install "
            "pyinstaller pywebview pythonnet",
            file=sys.stderr,
        )
        return False
    return True


def build_app() -> Path:
    import PyInstaller.__main__

    print(f"building the app (VPnGate {__version__}) ...")
    PyInstaller.__main__.run([
        str(ROOT / "packaging" / "vpngate_app.py"),
        "--name", "VPnGate",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon", str(ROOT / "vpngate" / "icon.ico"),
        "--version-file", str(write_version_file()),
        "--add-data", f"{ROOT / 'vpngate' / 'web'};vpngate/web",
        "--add-data", f"{ROOT / 'vpngate' / 'icon.ico'};vpngate",
        "--add-data", f"{ROOT / 'vpngate' / 'icon-active.ico'};vpngate",
        "--add-data", f"{ROOT / 'vpngate' / 'icon-offline.ico'};vpngate",
        "--collect-all", "webview",
        "--hidden-import", "clr_loader",
        "--hidden-import", "pythonnet",
        "--hidden-import", "vpngate.desktop",
        "--hidden-import", "vpngate.tray",
        "--hidden-import", "vpngate.api",
        "--paths", str(ROOT),
        "--distpath", str(DIST),
        "--workpath", str(WORK / "app"),
        "--specpath", str(WORK / "app"),
    ])
    return DIST / "VPnGate"


def build_uninstaller(app_dir: Path) -> Path:
    import PyInstaller.__main__

    name = "Uninstall VPnGate"
    print(f"building the uninstaller ({name}.exe) ...")
    PyInstaller.__main__.run([
        str(ROOT / "packaging" / "vpngate_uninstall.py"),
        "--name", name,
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon", str(ROOT / "vpngate" / "icon.ico"),
        "--version-file", str(write_version_file(
            f"{name}.exe", "Uninstall VPnGate")),
        "--paths", str(ROOT),
        "--distpath", str(app_dir),
        "--workpath", str(WORK / "uninstall"),
        "--specpath", str(WORK / "uninstall"),
    ])
    return app_dir / f"{name}.exe"


def build_installer(app_dir: Path) -> Path:
    import PyInstaller.__main__

    name = f"VPnGate-Setup-{__version__}"
    print(f"building the installer ({name}.exe) ...")
    PyInstaller.__main__.run([
        str(ROOT / "packaging" / "installer.py"),
        "--name", name,
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon", str(ROOT / "vpngate" / "icon.ico"),
        "--version-file", str(write_version_file()),
        "--add-data", f"{app_dir};payload",
        "--add-data", f"{ROOT / 'vpngate' / 'icon.ico'};.",
        "--paths", str(ROOT),
        "--distpath", str(DIST),
        "--workpath", str(WORK / "setup"),
        "--specpath", str(WORK / "setup"),
    ])
    return DIST / f"{name}.exe"


def main() -> int:
    if not require_deps():
        return 1
    installer_version = None
    source = (ROOT / "packaging" / "installer.py").read_text(encoding="utf-8")
    for line in source.splitlines():
        if line.startswith("VERSION = "):
            value = line.split("=", 1)[1].split("#", 1)[0].strip()
            installer_version = value.strip('"').strip("'")
            break
    if installer_version != __version__:
        print(
            f"packaging/installer.py VERSION is {installer_version!r} but the app is "
            f"{__version__!r}; keep them equal.",
            file=sys.stderr,
        )
        return 1

    app_dir = build_app()
    exe = app_dir / "VPnGate.exe"
    if not exe.is_file():
        print(f"the app build produced no exe in {app_dir}", file=sys.stderr)
        return 1
    uninstaller = build_uninstaller(app_dir)
    if not uninstaller.is_file():
        print("the uninstaller build produced no exe", file=sys.stderr)
        return 1

    size = sum(item.stat().st_size for item in app_dir.rglob("*") if item.is_file())
    print(f"  {exe}  ({size / 1_048_576:.1f} MiB, {sum(1 for _ in app_dir.rglob('*'))} files)")
    print(f"  {uninstaller}  ({uninstaller.stat().st_size / 1_048_576:.1f} MiB)")

    installer = build_installer(app_dir)
    if not installer.is_file():
        print("the installer build produced no exe", file=sys.stderr)
        return 1
    print(f"  {installer}  ({installer.stat().st_size / 1_048_576:.1f} MiB)")
    print("\nnext: dist\\VPnGate\\VPnGate.exe --selftest   (verifies WebView2 + API)")
    print(f"      {installer.name} --dry-run            (prints the install plan)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
