"""Install, uninstall and shortcut plumbing for the Windows desktop app.

One module so the installer exe (``packaging/installer.py``) and the installed
app (``VPnGate.exe --uninstall``) share exactly the same steps: no duplicated
registry keys, no uninstall path that forgets the startup entry or the firewall
rule.

Everything is stdlib. Shortcuts go through the shell's own ``WScript.Shell``
COM object, which is what a native installer uses, so they get the proper icon,
working directory and uninstall behaviour from Apps & features.

Safety: ``uninstall`` refuses to run on a source checkout. It only deletes a
folder it can prove is an installation (a ``VPnGate.exe`` plus either an
uninstall registry entry or a location under Program Files / LocalAppData).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "VPnGate"
EXE_NAME = "VPnGate.exe"
UNINSTALLER_NAME = "Uninstall VPnGate.exe"
PUBLISHER = "VPnGate"
DESCRIPTION = "VPnGate VPN client"
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_NAME}"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "VPnGate"
FIREWALL_RULE = "vpngate-ipv6-block"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# -- locations -------------------------------------------------------------


def install_root(machine: bool = True) -> Path:
    if machine:
        base = os.environ.get("ProgramFiles") or r"C:\Program Files"
    else:
        base = os.path.join(
            os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"),
            "Programs",
        )
    return Path(base) / APP_NAME


def state_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def start_menu_dir(machine: bool = True) -> Path:
    if machine:
        base = os.environ.get("ProgramData") or r"C:\ProgramData"
    else:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def desktop_dir(machine: bool = True) -> Path:
    if machine:
        public = os.environ.get("PUBLIC") or r"C:\Users\Public"
        return Path(public) / "Desktop"
    return Path(os.environ.get("USERPROFILE") or str(Path.home())) / "Desktop"


def start_menu_link(machine: bool = True) -> Path:
    return start_menu_dir(machine) / f"{APP_NAME}.lnk"


def desktop_link(machine: bool = True) -> Path:
    return desktop_dir(machine) / f"{APP_NAME}.lnk"


# -- small helpers ---------------------------------------------------------


def is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def quiet(cmd: list[str], *, timeout: float = 90.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return completed.returncode, ((completed.stdout or "") + (completed.stderr or "")).strip()


def _powershell(script: str, *, timeout: float = 60.0) -> tuple[int, str]:
    return quiet(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    )


def elevate(extra_args: list[str] | None = None) -> bool:
    """Relaunch this program elevated. True when the UAC prompt was accepted."""
    try:
        import ctypes

        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = subprocess.list2cmdline(list(extra_args or sys.argv[1:]))
        else:
            exe = sys.executable
            params = subprocess.list2cmdline(list(extra_args or sys.argv))
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, str(Path.cwd()), 1
        )
        return int(result) > 32
    except (AttributeError, OSError):
        return False


# -- shortcuts -------------------------------------------------------------


def _quote(text: str) -> str:
    return str(text).replace("'", "''")


def create_shortcut(
    link: Path,
    target: Path,
    *,
    arguments: str = "",
    description: str = DESCRIPTION,
    icon: str | None = None,
) -> tuple[bool, str]:
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"could not create {link.parent}: {exc}"
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{link}'); "
        "$s.TargetPath = '{target}'; "
        "$s.Arguments = '{args}'; "
        "$s.WorkingDirectory = '{work}'; "
        "$s.IconLocation = '{icon}'; "
        "$s.Description = '{desc}'; "
        "$s.Save()"
    ).format(
        link=_quote(link),
        target=_quote(target),
        args=_quote(arguments),
        work=_quote(target.parent),
        icon=_quote(icon or f"{target},0"),
        desc=_quote(description),
    )
    code, output = _powershell(script, timeout=45.0)
    if code != 0 or not link.exists():
        return False, output[:200] or f"exit {code}"
    return True, str(link)


def remove_shortcut(link: Path) -> bool:
    try:
        link.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


# -- registry --------------------------------------------------------------


def _uninstall_access() -> int:
    import winreg

    return (
        winreg.KEY_READ | winreg.KEY_WRITE
        | getattr(winreg, "KEY_WOW64_64KEY", 0)
    )


def write_uninstall_entry(machine: bool, target: Path, version: str) -> None:
    import winreg

    hive = winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER
    exe = target / EXE_NAME
    uninstaller = target / UNINSTALLER_NAME
    # Apps & features points at the uninstaller shipped in the install folder;
    # older installs that lack it keep using the app's own --uninstall switch.
    uninstall_string = (
        f'"{uninstaller}"' if uninstaller.is_file() else f'"{exe}" --uninstall'
    )
    quiet_string = (
        f'"{uninstaller}" --yes' if uninstaller.is_file() else f'"{exe}" --uninstall --yes'
    )
    values = {
        "DisplayName": APP_NAME,
        "DisplayVersion": version,
        "Publisher": PUBLISHER,
        "DisplayIcon": f"{exe},0",
        "InstallLocation": str(target),
        "UninstallString": uninstall_string,
        "QuietUninstallString": quiet_string,
        "InstallDate": time.strftime("%Y%m%d"),
        "NoModify": 1,
    }
    try:
        size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
        values["EstimatedSize"] = max(1, size // 1024)
    except OSError:
        pass
    with winreg.CreateKeyEx(hive, UNINSTALL_KEY, 0, _uninstall_access()) as key:
        for name, value in values.items():
            kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(key, name, 0, kind, value)


def remove_uninstall_entry() -> None:
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            # DeleteKeyEx(key, sub_key, access, reserved): the access flag is
            # the third argument, not the fourth.
            winreg.DeleteKeyEx(
                hive, UNINSTALL_KEY, access=getattr(winreg, "KEY_WOW64_64KEY", 0)
            )
        except OSError:
            continue


def read_registration() -> tuple[Path, str] | None:
    """(install location, version) from Apps & features, if registered."""
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKeyEx(
                hive, UNINSTALL_KEY, 0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
            )
        except OSError:
            continue
        try:
            location, _kind = winreg.QueryValueEx(key, "InstallLocation")
            try:
                version, _kind = winreg.QueryValueEx(key, "DisplayVersion")
            except OSError:
                version = ""
        except OSError:
            location, version = "", ""
        finally:
            key.Close()
        if location and (Path(location) / EXE_NAME).is_file():
            return Path(location), str(version)
    return None


def installed_dir() -> Path | None:
    """Where an existing machine- or user-wide install lives, if any."""
    entry = read_registration()
    if entry is not None:
        return entry[0]
    for machine in (True, False):
        candidate = install_root(machine)
        if (candidate / EXE_NAME).is_file():
            return candidate
    return None


def same_folder(left: Path | str, right: Path | str) -> bool:
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(
        os.path.abspath(str(right))
    )


@dataclass(frozen=True)
class InstallInfo:
    """An installation found on this PC, described the way the setup wizard needs it."""

    target: Path
    version: str
    machine: bool
    registered: bool

    @property
    def exe(self) -> Path:
        return self.target / EXE_NAME

    @property
    def uninstaller(self) -> Path:
        return self.target / UNINSTALLER_NAME


def inspect_install(target: Path | None = None) -> InstallInfo | None:
    """Describe an existing installation, or None when this PC has none.

    ``target`` is where the setup window is pointing: an existing app there
    counts as an installation even when the registry entry is missing, so a
    half-removed copy can still be repaired or uninstalled.
    """
    registered = read_registration()
    folder: Path | None = None
    version = ""
    is_registered = False
    if target is not None and (Path(target) / EXE_NAME).is_file():
        folder = Path(target)
        if registered is not None and same_folder(registered[0], folder):
            version, is_registered = registered[1], True
    elif registered is not None:
        folder, version, is_registered = registered[0], registered[1], True
    else:
        for machine in (True, False):
            candidate = install_root(machine)
            if (candidate / EXE_NAME).is_file():
                folder = candidate
                break
    if folder is None:
        return None
    return InstallInfo(folder, version, needs_admin(folder), is_registered)


def missing_files(source: Path, target: Path) -> list[str]:
    """Files the target lacks, or that differ in size, compared with ``source``."""
    source, target = Path(source), Path(target)
    missing: list[str] = []
    for item in sorted(source.rglob("*")):
        if not item.is_file():
            continue
        relative = item.relative_to(source)
        counterpart = target / relative
        try:
            if not counterpart.is_file() or counterpart.stat().st_size != item.stat().st_size:
                missing.append(str(relative))
        except OSError:
            missing.append(str(relative))
    if not (target / EXE_NAME).is_file() and EXE_NAME not in missing:
        missing.insert(0, EXE_NAME)
    return missing


def verify_install(
    source: Path, target: Path, info: InstallInfo | None = None
) -> list[str]:
    """Everything wrong with an installation, in plain words (empty = healthy)."""
    target = Path(target)
    missing = missing_files(source, target)
    problems = [f"{name} is missing or damaged" for name in missing[:8]]
    if len(missing) > 8:
        problems.append(f"and {len(missing) - 8} more files")
    found = info if info is not None else inspect_install(target)
    if found is None or not found.registered:
        problems.append("not listed in Apps & features")
    return problems


def set_autostart(exe: Path, enabled: bool = True) -> None:
    import winreg

    with winreg.OpenKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, f'"{exe}" --minimized')
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


def remove_autostart() -> None:
    try:
        set_autostart(Path(EXE_NAME), enabled=False)
    except OSError:
        pass


# -- running app -----------------------------------------------------------


def _ui_info() -> dict:
    """The port/token/pid the running window wrote on start-up, if any."""
    try:
        info = json.loads((state_root() / "ui.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def _pid_alive(pid: int) -> bool:
    """True while a process with that pid still exists."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _running_pids() -> list[int]:
    """Every VPnGate process: the pid in ui.json plus any image with our name.

    The recorded pid covers a normal run; the image-name sweep covers a window
    whose ui.json was removed or is stale after a version change, which is what
    otherwise leaves a file locked with nothing to blame it on.
    """
    pids: list[int] = []
    recorded = _ui_info().get("pid")
    if isinstance(recorded, int) and _pid_alive(recorded):
        pids.append(recorded)
    if os.name == "nt":
        code, out = quiet(
            ["tasklist", "/FI", f"IMAGENAME eq {EXE_NAME}", "/FO", "CSV", "/NH"],
            timeout=20.0,
        )
        if code == 0:
            for line in out.splitlines():
                fields = [part.strip('"') for part in line.split('","')]
                if len(fields) >= 2 and fields[0].lower() == EXE_NAME.lower():
                    try:
                        pid = int(fields[1])
                    except ValueError:
                        continue
                    if pid not in pids:
                        pids.append(pid)
    return [pid for pid in pids if _pid_alive(pid)]


def _wait_for_exit(pids: list[int], timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not any(_pid_alive(pid) for pid in pids):
            return True
        time.sleep(0.15)
    return not any(_pid_alive(pid) for pid in pids)


def _force_close(pid: int) -> None:
    """End this VPnGate and its WebView2 children, which hold the DLLs open."""
    if os.name != "nt":
        return
    quiet(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=20.0)
    _wait_for_exit([pid], 8.0)


def quit_running_app(timeout: float = 8.0) -> bool:
    """Get a running VPnGate out of the way so its files can be replaced.

    The graceful route is the window's own ``/api/quit``. Success is judged by
    the process actually being gone, not by the request being accepted: the exe
    and the WebView2 DLLs stay locked while it shuts down, which is what made an
    update fail with "the file is being accessed by another process". Anything
    still alive after ``timeout`` is closed by pid, children included. Returns
    True when no VPnGate process is left.
    """
    import urllib.request

    pids = _running_pids()
    info = _ui_info()
    port, token = info.get("port"), info.get("token")
    if pids and port and token:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/quit",
            data=b"{}",
            headers={"X-VPNGate-Token": str(token), "Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(request, timeout=4.0).close()
        except (OSError, ValueError):
            pass
    if pids and not _wait_for_exit(pids, timeout):
        for pid in [pid for pid in pids if _pid_alive(pid)]:
            _force_close(pid)
    gone = not [pid for pid in pids if _pid_alive(pid)]
    if gone:
        try:
            (state_root() / "ui.json").unlink()
        except OSError:
            pass
    return gone


def _copy_tree(source: Path, target: Path, *, attempts: int = 8) -> list[str]:
    """Copy every file from ``source`` into ``target``, retrying locked ones.

    A file another process still has open fails with a sharing violation, so
    each file is retried with a growing delay. Returns the files that could not
    be written, so the caller can report them by name instead of failing with a
    bare OSError half way through an update.
    """
    blocked: list[str] = []
    for item in source.rglob("*"):
        if not item.is_file():
            continue
        relative = item.relative_to(source)
        destination = target / relative
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            blocked.append(str(relative))
            continue
        delay = 0.15
        for attempt in range(attempts):
            try:
                shutil.copy2(item, destination)
                break
            except PermissionError:
                if attempt + 1 >= attempts:
                    blocked.append(str(relative))
                    break
                time.sleep(delay)
                delay = min(delay * 2, 1.6)
    return blocked


# -- install ---------------------------------------------------------------


def install(
    source: Path,
    target: Path,
    *,
    machine: bool = True,
    version: str = "",
    desktop_shortcut: bool = True,
    start_menu_shortcut: bool = True,
    autostart: bool = True,
    log=print,
) -> list[str]:
    """Copy a built app into ``target`` and register it. Returns done steps."""
    source, target = Path(source), Path(target)
    done: list[str] = []

    if not (source / EXE_NAME).is_file():
        raise FileNotFoundError(f"{source} does not contain {EXE_NAME}")
    if not quit_running_app():
        log("VPnGate is running and did not close; some files may be in use")

    log(f"Installing to {target}")
    damaged = len(missing_files(source, target)) if target.is_dir() else 0
    target.mkdir(parents=True, exist_ok=True)
    blocked = _copy_tree(source, target)
    if blocked:
        # The app may have been started again during the copy; close it once more
        # and retry only what failed.
        log(f"{len(blocked)} files are in use, asking VPnGate to close again")
        quit_running_app(timeout=5.0)
        blocked = _copy_tree(source, target)
    if blocked:
        shown = ", ".join(blocked[:4]) + ("..." if len(blocked) > 4 else "")
        raise OSError(
            f"VPnGate is still running and keeps {len(blocked)} file(s) open "
            f"({shown}). Close VPnGate, including the tray icon, then run this "
            "setup again."
        )
    remaining = missing_files(source, target)
    if remaining:
        done.append(f"{len(remaining)} files could not be written")
    elif damaged:
        done.append(f"Repaired {damaged} files in {target}")
    else:
        done.append(f"Files copied to {target}")

    exe = target / EXE_NAME
    if start_menu_shortcut:
        ok, detail = create_shortcut(start_menu_link(machine), exe)
        if ok:
            done.append("Start menu shortcut")
        else:
            log(f"Start menu shortcut failed: {detail}")
    if desktop_shortcut:
        ok, detail = create_shortcut(desktop_link(machine), exe)
        if ok:
            done.append("Desktop shortcut")
        else:
            log(f"Desktop shortcut failed: {detail}")

    write_uninstall_entry(machine, target, version or "")
    done.append("Added to Apps & features")

    if autostart:
        try:
            set_autostart(exe, True)
            done.append("Starts with Windows")
        except OSError as exc:
            log(f"Startup entry failed: {exc}")
    return done


def is_installed(target: Path) -> bool:
    return (Path(target) / EXE_NAME).is_file()


def needs_admin(target: Path) -> bool:
    """A machine-wide install lives under Program Files and needs elevation.

    A per-user install (LocalAppData) can be removed by the user who made it,
    so it must not trigger a UAC prompt.
    """
    program_files = (os.environ.get("ProgramFiles") or r"C:\Program Files").lower()
    try:
        return str(Path(target).resolve()).lower().startswith(program_files)
    except OSError:
        return False


# -- uninstall -------------------------------------------------------------


def _delete_folder_soon(target: Path) -> None:
    """Remove the install folder after this process exits (it locks its exe).

    A tiny batch file retries for a minute: the uninstaller runs from the very
    exe it is deleting, so the first attempts fail until Windows releases the
    image. ``timeout`` cannot be used - a detached process has no console to
    read - so ``ping`` provides the delay.
    """
    target = Path(target)
    script = Path(tempfile.gettempdir()) / f"vpngate-uninstall-{os.getpid()}.cmd"
    body = (
        "@echo off\r\n"
        "set /a tries=0\r\n"
        "ping -n 3 127.0.0.1 >nul 2>&1\r\n"
        ":retry\r\n"
        f'rmdir /s /q "{target}" >nul 2>&1\r\n'
        f'if not exist "{target}" goto done\r\n'
        "set /a tries+=1\r\n"
        "if %tries% GEQ 30 goto done\r\n"
        "ping -n 2 127.0.0.1 >nul 2>&1\r\n"
        "goto retry\r\n"
        ":done\r\n"
        'del "%~f0" >nul 2>&1\r\n'
    )
    try:
        script.write_text(body, encoding="ascii", errors="replace")
    except OSError:
        return
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        ["cmd", "/c", str(script)], creationflags=flags, close_fds=True,
        cwd=str(Path(tempfile.gettempdir())),
    )


def uninstall(*, purge: bool = False, log=print, target: Path | None = None) -> list[str]:
    """Remove the app: files, shortcuts, registry, startup entry, firewall rule.

    ``target`` lets the uninstaller in the install folder remove that very
    folder even when the Apps & features entry has already gone missing.
    """
    folder = Path(target) if target is not None else installed_dir()
    if folder is None:
        raise FileNotFoundError("VPnGate does not look installed")
    if not (folder / EXE_NAME).is_file():
        raise FileNotFoundError(f"{folder} does not contain {EXE_NAME}")
    target = folder

    done: list[str] = []
    quit_running_app()
    _delete_folder_soon(target)
    done.append(f"Removing {target}")

    for machine in (True, False):
        if remove_shortcut(start_menu_link(machine)):
            done.append("Start menu shortcut removed")
        if remove_shortcut(desktop_link(machine)):
            done.append("Desktop shortcut removed")

    remove_autostart()
    done.append("Startup entry removed")

    code, _out = quiet(["netsh", "advfirewall", "firewall", "delete", "rule",
                        f"name={FIREWALL_RULE}"], timeout=45.0)
    if code == 0:
        done.append("IPv6 firewall rule removed")

    remove_uninstall_entry()
    done.append("Removed from Apps & features")

    if purge:
        for folder in (state_root(),):
            try:
                shutil.rmtree(folder, ignore_errors=True)
                done.append(f"Deleted {folder}")
            except OSError:
                pass
    return done


MB_YESNO = 0x0004
MB_OK = 0x0000
MB_ICONQUESTION = 0x0020
MB_ICONINFORMATION = 0x0040
MB_ICONWARNING = 0x0030
MB_SETFOREGROUND = 0x00010000
IDYES = 6


def message(text: str, *, title: str = APP_NAME, flags: int = MB_OK | MB_ICONINFORMATION) -> int:
    """A native message box, so the uninstaller needs no GUI toolkit."""
    try:
        import ctypes

        return int(ctypes.windll.user32.MessageBoxW(None, text, title, flags | MB_SETFOREGROUND))
    except (AttributeError, OSError):
        print(text, file=sys.stderr)
        return IDYES


def confirm_uninstall(purge: bool = False, *, target: Path | None = None) -> int:
    """`VPnGate.exe --uninstall`: ask, elevate if needed, then remove."""
    if not getattr(sys, "frozen", False):
        print("This copy is not an installation; nothing was removed.", file=sys.stderr)
        return 1
    found = Path(target) if target is not None else installed_dir()
    if found is None or not (found / EXE_NAME).is_file():
        message("VPnGate does not look installed; nothing was removed.",
                flags=MB_OK | MB_ICONWARNING)
        return 1
    target = found
    if needs_admin(target) and not is_admin():
        if elevate(sys.argv[1:]):
            return 0
        return 1

    answer = message(
        f"Remove {APP_NAME} from this PC?\n\n"
        "The tunnel is closed and IPv6 is restored. Your settings stay in\n"
        f"{state_root()} unless you purge them.\n\nRemove it now?",
        title=f"Uninstall {APP_NAME}",
        flags=MB_YESNO | MB_ICONQUESTION,
    )
    if answer != IDYES:
        return 0
    try:
        steps = uninstall(purge=purge, log=lambda item: None, target=target)
    except (OSError, FileNotFoundError) as exc:
        message(f"{APP_NAME} could not be removed: {exc}",
                flags=MB_OK | MB_ICONWARNING)
        return 1
    message(f"{APP_NAME} was removed.\n\n" + "\n".join(steps))
    return 0


def quiet_uninstall(*, target: Path | None = None) -> int:
    """`VPnGate.exe --uninstall --yes`: no UI, exit code only."""
    if not getattr(sys, "frozen", False):
        print("This copy is not an installation; nothing was removed.", file=sys.stderr)
        return 1
    found = Path(target) if target is not None else installed_dir()
    if found is None or not (found / EXE_NAME).is_file():
        print("VPnGate does not look installed; nothing was removed.", file=sys.stderr)
        return 1
    if needs_admin(found) and not is_admin():
        if elevate(sys.argv[1:]):
            return 0
        return 1
    try:
        steps = uninstall(log=lambda message: None, target=found)
    except (OSError, FileNotFoundError) as exc:
        print(f"uninstall failed: {exc}", file=sys.stderr)
        return 1
    for step in steps:
        print(step)
    return 0
