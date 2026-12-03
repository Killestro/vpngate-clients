r"""Source of ``VPnGate-Setup-<version>.exe``: installs the desktop app on Windows.

    .vpngate/build-venv/Scripts/python.exe packaging/build_exe.py

The setup exe carries the built app in its own bundle, so it is the only file a
user downloads. It installs machine-wide by default (Program Files, all users,
Start menu + desktop shortcuts, an entry in Apps & features, optional start with
Windows) and asks for Administrator once; ``--user`` installs into
``%LOCALAPPDATA%\\Programs`` with no prompt at all.

The window works out what is already on the PC before it draws anything:

* nothing installed - a plain install with the scope, location and options;
* VPnGate already there - the version, whether every file is present, and a
  choice between Repair (restore missing or damaged files), Update (when this
  setup is newer) and Uninstall.

Every install also drops ``Uninstall VPnGate.exe`` next to ``VPnGate.exe``, and
that is what Apps & features runs. All the real work is in ``vpngate.setup`` so
the installed app can remove itself through the same code.

Flags
  --silent            no UI, log to %TEMP%\VPnGate-setup.log, exit code only
  --user              per-user install (no Administrator)
  --machine           all-users install (default)
  --dir PATH          install somewhere else
  --no-shortcuts      skip the Start menu and desktop shortcuts
  --no-autostart      do not add the "start with Windows" entry
  --uninstall         remove an existing installation
  --purge             with --uninstall: also delete settings and logs
  --dry-run           print what would happen, change nothing
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "1.2.1"  # must match vpngate/__init__.py; build_exe.py enforces it

sys.path.insert(0, str(ROOT.parent))

from vpngate import setup  # noqa: E402

ACTION_INSTALL = "install"
ACTION_REPAIR = "repair"
ACTION_UPDATE = "update"
ACTION_UNINSTALL = "uninstall"

VERBS = {
    ACTION_INSTALL: "Install",
    ACTION_REPAIR: "Repair",
    ACTION_UPDATE: "Update",
    ACTION_UNINSTALL: "Remove",
}


def payload_dir() -> Path:
    """The built app: inside the one-file bundle, or dist/ when run from source."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "payload"
    return ROOT.parent / "dist" / "VPnGate"


def icon_path() -> Path | None:
    if getattr(sys, "frozen", False):
        candidate = Path(getattr(sys, "_MEIPASS")) / "icon.ico"
    else:
        candidate = ROOT.parent / "vpngate" / "icon.ico"
    return candidate if candidate.is_file() else None


def version_tuple(text: str) -> tuple[int, ...]:
    parts = [int(piece) for piece in str(text).split(".") if piece.strip().isdigit()]
    return tuple(parts) if parts else (0,)


# -- command line ----------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="VPnGate-Setup", add_help=True)
    parser.add_argument("--silent", action="store_true", help="no UI")
    parser.add_argument("--user", action="store_true", help="install for this user only")
    parser.add_argument("--machine", action="store_true", help="install for all users")
    parser.add_argument("--dir", default="", help="install directory")
    parser.add_argument("--no-shortcuts", action="store_true")
    parser.add_argument("--no-autostart", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--purge", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def target_for(args) -> Path:
    return Path(args.dir) if args.dir else setup.install_root(not args.user)


# -- silent / dry run ------------------------------------------------------


def run_silent(args) -> int:
    lines: list[str] = []

    def log(message: str) -> None:
        lines.append(str(message))
        print(message, flush=True)

    try:
        if args.uninstall:
            target = setup.installed_dir()
            if target is None:
                log("VPnGate is not installed.")
                return 1
            if setup.needs_admin(target) and not setup.is_admin():
                log("elevation required to remove a machine-wide install")
                return 1
            for step in setup.uninstall(purge=args.purge, log=log):
                log(f"  {step}")
            log("Uninstall finished.")
            return 0

        target = target_for(args)
        if args.dry_run:
            log(f"payload: {payload_dir()}")
            log(f"target:  {target}")
            log(f"version: {VERSION}")
            log(f"machine: {not args.user}")
            installed = setup.inspect_install(target)
            if installed is None:
                log("state:   fresh install")
            else:
                log(f"state:   already installed ({installed.version or 'unknown version'}), "
                    f"{len(setup.missing_files(payload_dir(), installed.target))} files missing")
            return 0
        if not payload_dir().is_dir():
            log(f"payload missing: {payload_dir()}")
            return 1
        if setup.needs_admin(target) and not setup.is_admin():
            log("elevation required for a machine-wide install")
            return 1
        for step in setup.install(
            payload_dir(), target,
            machine=not args.user,
            version=VERSION,
            desktop_shortcut=not args.no_shortcuts,
            start_menu_shortcut=not args.no_shortcuts,
            autostart=not args.no_autostart,
            log=log,
        ):
            log(f"  {step}")
        log("Install finished.")
        return 0
    except (OSError, FileNotFoundError) as exc:
        log(f"failed: {exc}")
        return 1
    finally:
        try:
            log_path = Path(tempfile.gettempdir()) / "VPnGate-setup.log"
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass


# -- wizard ----------------------------------------------------------------


class Wizard:
    """A small, native-looking setup window that knows what is already installed."""

    def __init__(self, args) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.args = args
        self.events: queue.Queue = queue.Queue()
        self.done = False
        self.failed = False
        self.launch = None
        self.installed_to: Path | None = None

        self.payload = payload_dir()
        requested = Path(args.dir) if args.dir else None
        self.info = setup.inspect_install(requested)
        self.target = self.info.target if self.info is not None else target_for(args)
        self.total = sum(1 for item in self.payload.rglob("*") if item.is_file())
        self.missing = setup.missing_files(self.payload, self.target) if self.info else []
        self.problems = (
            setup.verify_install(self.payload, self.target, self.info)
            if self.info is not None
            else []
        )

        self.root = tk.Tk()
        self.root.title(f"VPnGate {VERSION} Setup")
        self.root.minsize(660, 620)
        self.root.geometry("700x720")
        self.root.resizable(True, True)
        icon = icon_path()
        if icon is not None:
            try:
                self.root.iconbitmap(str(icon))
            except tk.TclError:
                pass
        try:
            if "vista" in ttk.Style().theme_names():
                ttk.Style().theme_use("vista")
        except tk.TclError:
            pass

        self.action = tk.StringVar(value=self._default_action())

        self._build()
        self.root.after(120, self._drain)

    # -- detection -----------------------------------------------------
    def _default_action(self) -> str:
        if self.info is None:
            return ACTION_INSTALL
        if self.info.version and version_tuple(VERSION) > version_tuple(self.info.version):
            return ACTION_UPDATE
        return ACTION_REPAIR

    # -- layout --------------------------------------------------------
    def _build(self) -> None:
        tk, ttk = self.tk, self.ttk

        # Footer first and at the bottom: the log shrinks, never the buttons.
        footer = tk.Frame(self.root, padx=20, pady=12)
        footer.pack(side="bottom", fill="x")
        ttk.Separator(self.root, orient="horizontal").pack(side="bottom", fill="x")
        self.footer = footer
        self.primary = ttk.Button(footer, text=VERBS[self.action.get()], width=16,
                                  command=self._primary)
        self.primary.pack(side="right")
        self.secondary = ttk.Button(footer, text="Cancel", width=10, command=self._close)
        self.secondary.pack(side="right", padx=(0, 8))
        self.status = tk.Label(footer, anchor="w", font=("Segoe UI", 9), fg="#555555")
        self.status.pack(side="left", fill="x", expand=True)
        self.extra = tk.Frame(footer)
        self.extra.pack(side="left", padx=(14, 0))

        header = tk.Frame(self.root, bg="#101a2e", padx=22, pady=16)
        header.pack(fill="x")
        tk.Label(header, text="VPnGate", font=("Segoe UI Semibold", 20),
                 fg="#ffffff", bg="#101a2e").pack(anchor="w")
        tk.Label(header, text=f"VPNGate client for Windows {VERSION}",
                 font=("Segoe UI", 10), fg="#a8c2e8", bg="#101a2e").pack(anchor="w")

        body = tk.Frame(self.root, padx=22, pady=14)
        body.pack(fill="both", expand=True)
        self.body = body

        if self.info is None:
            tk.Label(
                body, justify="left", wraplength=610, font=("Segoe UI", 9),
                text=("Installs the VPnGate desktop app: window, tray icon with quick "
                      "settings, Windows notifications and automatic failover between "
                      "VPNGate relays. The SoftEther VPN Client (the tunnel driver) must "
                      "already be installed."),
            ).pack(anchor="w", pady=(0, 12))
        else:
            self._build_banner()
            self._build_actions()

        if self.info is None:
            tk.Label(body, text="Install for", font=("Segoe UI", 9, "bold")).pack(anchor="w")
            frames = tk.Frame(body)
            frames.pack(anchor="w", pady=(2, 10))
            self.scope = tk.StringVar(value="user" if self.args.user else "machine")
            ttk.Radiobutton(frames, text="All users (needs Administrator)",
                            value="machine", variable=self.scope,
                            command=self._sync_scope).pack(anchor="w")
            ttk.Radiobutton(frames, text="Just me (no Administrator)",
                            value="user", variable=self.scope,
                            command=self._sync_scope).pack(anchor="w")

        tk.Label(body, text="Install location", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        row = tk.Frame(body)
        row.pack(fill="x", pady=(2, 10))
        self.path_var = tk.StringVar(value=str(self.target))
        self.path_entry = ttk.Entry(row, textvariable=self.path_var)
        self.path_entry.pack(side="left", fill="x", expand=True)
        self.browse = ttk.Button(row, text="Browse...", command=self._browse)
        if self.info is None:
            self.browse.pack(side="left", padx=(6, 0))
        else:
            self.path_entry.configure(state="readonly")

        self.options = tk.Frame(body)
        self.options.pack(fill="x")
        self.shortcuts = tk.BooleanVar(value=not self.args.no_shortcuts)
        self.autostart = tk.BooleanVar(value=not self.args.no_autostart)
        ttk.Checkbutton(self.options, text="Create a desktop shortcut",
                        variable=self.shortcuts).pack(anchor="w")
        ttk.Checkbutton(self.options, text="Start VPnGate when I sign in",
                        variable=self.autostart).pack(anchor="w", pady=(2, 10))

        tk.Label(body, text="Details", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.log = tk.Text(body, height=7, font=("Consolas", 9), wrap="word",
                           relief="solid", borderwidth=1, state="disabled",
                           bg="#fbfbfb")
        self.log.pack(fill="both", expand=True, pady=(2, 0))

        self._sync_action()

    def _build_banner(self) -> None:
        tk = self.tk
        info = self.info
        assert info is not None
        frame = tk.Frame(self.body, bg="#eaf1fb", padx=12, pady=9)
        frame.pack(fill="x", pady=(0, 10))
        heading = (
            f"VPnGate {info.version} is already installed" if info.version
            else "VPnGate is already installed"
        )
        tk.Label(frame, text=heading, bg="#eaf1fb", fg="#102040",
                 font=("Segoe UI Semibold", 10)).pack(anchor="w")
        if self.missing:
            detail = (f"{info.target}  -  {len(self.missing)} of {self.total} files are "
                      "missing or damaged.")
        else:
            detail = f"{info.target}  -  all {self.total} files are present."
        tk.Label(frame, text=detail, bg="#eaf1fb", fg="#31435f", justify="left",
                 wraplength=600, font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))
        notes = [p for p in self.problems if "is missing or damaged" not in p]
        if notes:
            tk.Label(frame, text="; ".join(notes), bg="#eaf1fb", fg="#8a3a12",
                     justify="left", wraplength=600,
                     font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))

    def _build_actions(self) -> None:
        tk, ttk = self.tk, self.ttk
        assert self.info is not None
        box = tk.Frame(self.body)
        box.pack(fill="x", pady=(0, 10))
        tk.Label(box, text="What do you want to do?",
                 font=("Segoe UI", 9, "bold")).pack(anchor="w")
        choices: list[tuple[str, str]] = []
        if self.info.version and version_tuple(VERSION) > version_tuple(self.info.version):
            choices.append((ACTION_UPDATE,
                            f"Update to {VERSION} (installed: {self.info.version})"))
        choices.append((ACTION_REPAIR,
                        "Repair: check every file and restore what is missing"))
        choices.append((ACTION_UNINSTALL, "Uninstall: remove VPnGate from this PC"))
        for value, label in choices:
            ttk.Radiobutton(box, text=label, value=value, variable=self.action,
                            command=self._sync_action).pack(anchor="w", pady=(2, 0))

    # -- interactions --------------------------------------------------
    def _sync_scope(self) -> None:
        if not self.args.dir:
            self.path_var.set(str(setup.install_root(self.scope.get() == "machine")))

    def _sync_action(self) -> None:
        action = self.action.get()
        state = "disabled" if action == ACTION_UNINSTALL else "normal"
        for child in self.options.winfo_children():
            child.configure(state=state)
        self.primary.configure(text=VERBS[action], state="normal")
        self.status.configure(text=self._status_text(action),
                              fg="#8a3a12" if action == ACTION_UNINSTALL else "#555555")

    def _status_text(self, action: str) -> str:
        if action == ACTION_UNINSTALL:
            return "Removes the app, shortcuts and the startup entry; your settings stay."
        if action == ACTION_REPAIR:
            if self.missing:
                return f"Ready to repair {len(self.missing)} files."
            return "Ready to check every file and restore what is missing."
        if action == ACTION_UPDATE:
            return f"Ready to update {self.info.version} to {VERSION}."
        return "Ready to install."

    def _browse(self) -> None:
        from tkinter import filedialog

        chosen = filedialog.askdirectory(title="Install VPnGate in",
                                         initialdir=self.path_var.get())
        if chosen:
            self.path_var.set(chosen)

    def _write(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # -- work ----------------------------------------------------------
    def _primary(self) -> None:
        if self.done:
            self._close()
            return
        action = self.action.get()
        machine = self.info.machine if self.info is not None else self.scope.get() == "machine"
        if action == ACTION_UNINSTALL:
            assert self.info is not None
            target = self.info.target
        else:
            raw = self.path_var.get().strip()
            target = Path(raw) if raw else self.target

        if setup.needs_admin(target) and not setup.is_admin():
            if setup.elevate(sys.argv[1:] + ["--machine"]):
                self._close()
                return
            self._write("Administrator permission was declined; nothing was changed.")
            return

        if action == ACTION_UNINSTALL:
            answer = setup.message(
                "Remove VPnGate from this PC?\n\n"
                f"{target}\n\n"
                "The window and tray icon close, and shortcuts plus the startup entry "
                "are removed. Your settings stay in\n"
                f"{setup.state_root()}.",
                title=f"Uninstall {setup.APP_NAME}",
                flags=setup.MB_YESNO | setup.MB_ICONQUESTION,
            )
            if answer != setup.IDYES:
                return

        self._busy(action)
        shortcuts = self.shortcuts.get()
        autostart = self.autostart.get()
        if action == ACTION_UNINSTALL:
            threading.Thread(target=self._uninstall_worker, args=(target,),
                             daemon=True).start()
        else:
            threading.Thread(
                target=self._install_worker,
                args=(target, machine, shortcuts, autostart),
                daemon=True,
            ).start()

    def _busy(self, action: str) -> None:
        self.primary.configure(state="disabled")
        self.secondary.configure(state="disabled")
        self.path_entry.configure(state="disabled")
        self.browse.configure(state="disabled")
        for child in self.options.winfo_children():
            child.configure(state="disabled")
        self.status.configure(
            text="Removing..." if action == ACTION_UNINSTALL else f"{VERBS[action]}ing...",
            fg="#555555",
        )

    def _install_worker(self, target: Path, machine: bool,
                        shortcuts: bool, autostart: bool) -> None:
        try:
            steps = setup.install(
                self.payload, target,
                machine=machine,
                version=VERSION,
                desktop_shortcut=shortcuts,
                start_menu_shortcut=True,
                autostart=autostart,
                log=lambda message: self.events.put(("log", message)),
            )
            self.events.put(("installed", (target, steps)))
        except (OSError, FileNotFoundError) as exc:
            self.events.put(("error", str(exc)))

    def _uninstall_worker(self, target: Path) -> None:
        try:
            steps = setup.uninstall(target=target,
                                    log=lambda message: self.events.put(("log", message)))
            self.events.put(("uninstalled", steps))
        except (OSError, FileNotFoundError) as exc:
            self.events.put(("error", str(exc)))

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._write(str(payload))
                elif kind == "installed":
                    self._finish_install(*payload)
                elif kind == "uninstalled":
                    self._finish_uninstall(payload)
                elif kind == "error":
                    self.done = True
                    self.failed = True
                    self._write(f"Failed: {payload}")
                    self.status.configure(text="That did not work.", fg="#8a3a12")
                    self.primary.configure(state="normal", text="Retry")
                    self.secondary.configure(state="normal")
                    self.path_entry.configure(state="normal")
                    for child in self.options.winfo_children():
                        child.configure(state="normal")
        except queue.Empty:
            pass
        if not self.done:
            self.root.after(120, self._drain)

    def _finish_install(self, target: Path, steps: list[str]) -> None:
        self.done = True
        for step in steps:
            self._write(f"  {step}")
        self._write("Done.")
        self.installed_to = target
        self.status.configure(text=f"Installed in {target}", fg="#1c6b34")
        self.primary.configure(text="Finish", state="normal", command=self._close)
        self.secondary.configure(text="Close", state="normal", command=self._close)
        self.launch = self.tk.BooleanVar(value=True)
        self.ttk.Checkbutton(self.extra, text="Launch VPnGate now",
                             variable=self.launch).pack(side="left")

    def _finish_uninstall(self, steps: list[str]) -> None:
        self.done = True
        for step in steps:
            self._write(f"  {step}")
        self._write("Removed.")
        self.status.configure(text="VPnGate was removed.", fg="#1c6b34")
        self.primary.configure(text="Close", state="normal", command=self._close)
        self.secondary.pack_forget()

    def _close(self) -> None:
        if self.launch is not None and self.launch.get() and self.installed_to is not None:
            try:
                os.startfile(str(Path(self.installed_to) / setup.EXE_NAME))  # type: ignore[attr-defined]
            except OSError:
                pass
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return 0 if not self.failed else 1


# -- entry -----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.uninstall and not args.silent:
        return setup.confirm_uninstall(purge=args.purge)
    if args.silent or args.dry_run:
        return run_silent(args)
    if not payload_dir().is_dir():
        print(f"payload missing: {payload_dir()}", file=sys.stderr)
        return 1
    if not args.user and not setup.is_admin():
        # One UAC prompt up front, so the wizard never fails half way.
        if setup.elevate(sys.argv[1:] + ["--machine"]):
            return 0
        print("administrator permission declined", file=sys.stderr)
        return 1
    return Wizard(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
