"""The Windows desktop app: WebView2 window, tray icon, local control server.

Why this shape:

* the window is WebView2 through ``pywebview`` - a real Chromium renderer in a
  native Win32 window, so the UI can be a modern HTML/CSS app instead of Tk
  widgets, while the brain stays the same stdlib Python;
* the UI talks to Python over a **loopback HTTP server** with a per-launch
  token, so the page is a plain web app (no JS bridge to keep in sync) and a
  browser can be used as a fallback if WebView2 is missing;
* closing the window hides it: the app lives in the notification area, which is
  where a VPN client belongs. Quitting is explicit, and it leaves the tunnel
  exactly as the CLI does (the SoftEther service owns it).

``--minimized`` starts in the tray (used by "start with Windows");
``--selftest`` opens the window, waits for the page to report back, then quits -
that is how the frozen build is verified without a human.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, api, config, tray

def _asset_root() -> Path:
    """Where web/ and the icons live, from source or inside a frozen bundle."""
    here = Path(__file__).resolve().parent
    if (here / "web").is_dir():
        return here
    bundled = Path(getattr(sys, "_MEIPASS", here)) / "vpngate"
    return bundled if (bundled / "web").is_dir() else here


WEB_DIR = _asset_root() / "web"
ICON = _asset_root() / "icon.ico"
ICON_ACTIVE = _asset_root() / "icon-active.ico"
# The tray shows a red badge while there is no tunnel and a green one while
# connected. Older bundles may not carry the red variant, so fall back to the
# regular app icon rather than showing no icon at all.
ICON_OFFLINE = _asset_root() / "icon-offline.ico"
if not ICON_OFFLINE.is_file():
    ICON_OFFLINE = ICON
UI_STATE_FILE = "ui.json"
MUTEX_NAME = "Local\\VPnGateDesktop"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

# -- native prompts --------------------------------------------------------

MB_YESNO = 0x0004
MB_YESNOCANCEL = 0x0003
MB_ICONWARNING = 0x0030
MB_DEFBUTTON2 = 0x0100
MB_DEFBUTTON3 = 0x0200
MB_TOPMOST = 0x00040000
MB_SETFOREGROUND = 0x00010000
IDYES = 6
IDNO = 7
IDCANCEL = 2


def _message(text: str, title: str, flags: int) -> int:
    """A native warning box, owned by the app window when there is one."""
    try:
        user32 = ctypes.windll.user32
        return int(user32.MessageBoxW(None, text, title, flags))
    except (AttributeError, OSError):
        # Not on Windows (or no shell): never block the caller.
        return IDYES


def _confirm_disconnect() -> bool:
    return _message(
        "Disconnect from the current relay?\n\n"
        "VPnGate tears the tunnel down and restores your normal IPv4 route "
        "and any IPv6 setting it changed. Browsing will use your ISP again.",
        "VPnGate - disconnect",
        MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_TOPMOST | MB_SETFOREGROUND,
    ) == IDYES


def _confirm_quit() -> bool:
    return _message(
        "Quit VPnGate?\n\n"
        "The tunnel is disconnected first, your normal route and IPv6 settings "
        "are restored, and then the app exits.",
        "VPnGate - quit and disconnect?",
        MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_TOPMOST | MB_SETFOREGROUND,
    ) == IDYES


def _ask_close_to_quit() -> int:
    """Yes = quit and disconnect, No = tray, Cancel = stay open."""
    return _message(
        "Closing VPnGate will disconnect the tunnel and restore your normal "
        "connection before it exits.\n\n"
        "Yes: quit and disconnect\n"
        "No: keep running in the notification area\n"
        "Cancel: stay open",
        "VPnGate - quit and disconnect?",
        MB_YESNOCANCEL | MB_ICONWARNING | MB_DEFBUTTON3 | MB_TOPMOST | MB_SETFOREGROUND,
    )


# -- process plumbing ------------------------------------------------------


def _prepare_state_dir() -> None:
    """Installed builds keep state in %LOCALAPPDATA%, never next to the exe.

    Program Files is read-only for a normal user, so a state folder beside the
    exe would fail on the first write. Source runs keep the repository's
    ``.vpngate`` so the CLI and the app share one cache.
    """
    if not getattr(sys, "frozen", False):
        return
    if os.environ.get("VPNGATE_HOME"):
        return
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    os.environ["VPNGATE_HOME"] = str(Path(base) / "VPnGate")


def _prepare_streams():
    """A windowed exe has no stdout; every print goes to a log file instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    folder = config.state_dir() / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / "app.log", "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        handle = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = handle
    sys.stderr = handle
    return handle


def _set_dpi_aware() -> None:
    """Per-monitor DPI so the window is crisp on scaled displays."""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _app_user_model_id() -> None:
    """One taskbar group and one notification identity for the app."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VPnGate.Desktop")
    except (AttributeError, OSError):
        pass


def _single_instance() -> bool:
    """False when another copy already runs; that copy is asked to show itself."""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return True
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            _raise_other_instance()
            return False
        # Keep the handle alive for the process lifetime.
        _single_instance.handle = handle  # type: ignore[attr-defined]
        return True
    except (AttributeError, OSError):
        return True


def _raise_other_instance() -> None:
    import urllib.request

    try:
        raw = (config.state_dir() / UI_STATE_FILE).read_text(encoding="utf-8")
        info = json.loads(raw)
    except (OSError, ValueError):
        return
    port, token = info.get("port"), info.get("token")
    if not port or not token:
        return
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/show",
        data=b"{}",
        headers={"X-VPNGate-Token": str(token), "Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=3.0).close()
    except (OSError, ValueError):
        pass


def _style_window(hwnd: int) -> None:
    """Dark title bar, dark caption and our icon - the native frame only."""
    try:
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE, pre-20H1 id
            if dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(on), 4) == 0:
                break
        for attribute, colour in ((35, 0x1C1715), (34, 0x3A3733), (36, 0xEDEDED)):
            value = ctypes.c_uint(colour)  # COLORREF: 0x00BBGGRR
            dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), 4)
    except (AttributeError, OSError):
        pass
    try:
        user32 = ctypes.windll.user32
        for size, which in ((32, 1), (16, 0)):  # ICON_BIG, ICON_SMALL
            handle = user32.LoadImageW(None, str(ICON_ACTIVE), 1, size, size, 0x10)
            if handle:
                user32.SendMessageW(hwnd, 0x0080, which, handle)
    except (AttributeError, OSError):
        pass


# -- the app ---------------------------------------------------------------


class Desktop:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.hub = api.Hub(on_event=self._on_event)
        self.token = secrets.token_urlsafe(24)
        self.server: ThreadingHTTPServer | None = None
        self.tray: tray.Tray | None = None
        self.window = None
        self.url = ""
        self.port = 0
        self._ready = threading.Event()
        self._quitting = False
        self._prompting = False
        self._hidden = bool(args.minimized)

    # -- lifecycle -------------------------------------------------------
    def run(self) -> int:
        self.hub.start()
        self._start_server()
        self._start_tray()
        threading.Thread(target=self._tray_loop, name="vpngate-tray-state",
                         daemon=True).start()
        try:
            self._open_window()
        finally:
            self._shutdown()
        return 0

    def _start_server(self) -> None:
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = f"VPnGate/{__version__}"

            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
                app._handle(self, "GET")

            def do_POST(self):  # noqa: N802
                app._handle(self, "POST")

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"
        threading.Thread(
            target=self.server.serve_forever, name="vpngate-http", daemon=True
        ).start()
        try:
            (config.state_dir() / UI_STATE_FILE).write_text(
                json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _start_tray(self) -> None:
        self.tray = tray.Tray(
            title="VPnGate",
            icon=str(ICON_OFFLINE),
            icon_active=str(ICON_ACTIVE),
            menu=self._menu,
            on_left_click=self._toggle_window,
            tooltip="VPnGate",
        )
        if not self.tray.start():
            self.tray = None

    def _open_window(self) -> None:
        if self.args.web_only or not self._webview_available():
            self._open_browser()
            return
        import webview

        self.window = webview.create_window(
            title=f"VPnGate {__version__}",
            url=self.url,
            width=1180,
            height=780,
            min_size=(940, 640),
            background_color="#141419",
            text_select=False,
            hidden=self._hidden,
        )
        self.window.events.closing += self._on_closing
        self.window.events.loaded += self._on_loaded
        try:
            webview.start(
                self._after_start,
                icon=str(ICON),
                private_mode=False,
                storage_path=str(config.state_dir() / "webview"),
                gui="edgechromium",
            )
        except Exception as exc:  # WebView2 missing or refused to start
            print(f"webview failed: {exc}", file=sys.stderr)
            self.window = None
            self._open_browser()

    def _after_start(self) -> None:
        """Runs on a worker thread once the GUI loop is up."""
        if self.args.selftest:
            threading.Thread(target=self._selftest, name="selftest", daemon=True).start()

    def _webview_available(self) -> bool:
        try:
            import webview  # noqa: F401
        except Exception:
            return False
        return True

    def _open_browser(self) -> None:
        import webbrowser

        print(f"VPnGate UI (browser fallback): {self.url}", file=sys.stderr)
        try:
            webbrowser.open(self.url)
        except Exception:
            pass
        if self.args.selftest:
            self._selftest()
            return
        while not self._quitting:
            time.sleep(0.25)

    def _shutdown(self) -> None:
        self._quitting = True
        self.hub.stop()
        if self.tray is not None:
            self.tray.stop()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        try:
            path = config.state_dir() / UI_STATE_FILE
            info = json.loads(path.read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                path.unlink()
        except (OSError, ValueError):
            pass

    # -- window state ----------------------------------------------------
    def _on_loaded(self, *_args) -> None:
        try:
            hwnd = int(self.window.native.Handle.ToInt64())
            _style_window(hwnd)
        except Exception:
            pass

    def _on_closing(self):
        """The X button follows the close_action setting.

        ``tray`` hides silently - no notification, because the user asked for
        exactly that. ``quit`` warns first, then disconnects and restores the
        host before the process ends. Closing the window is never a surprise.
        """
        if self._quitting:
            return True
        if self._prompting:
            return False
        action = (getattr(self.hub.settings, "close_action", "tray") or "tray").lower()
        if action != "quit":
            self._hide_window()
            return False
        self._prompting = True
        try:
            answer = _ask_close_to_quit()
        finally:
            self._prompting = False
        if answer == IDCANCEL:
            return False
        if answer == IDNO:
            self._hide_window()
            return False
        self._quit(graceful=True)
        return False

    def _tray_loop(self) -> None:
        """Keep the green/red tray dot in step with the actual tunnel."""
        while not self._quitting:
            try:
                self._refresh_tray()
            except Exception:
                pass
            time.sleep(4.0)

    def _quit(self, *, graceful: bool = True) -> None:
        """Quit, optionally after a full disconnect + host restore."""
        if self._quitting:
            return
        self._quitting = True
        self._hide_window()

        def worker() -> None:
            if graceful:
                try:
                    # Same teardown as the Disconnect button: stop the watchdog,
                    # disconnect SoftEther, put the IPv4 route back, remove the
                    # IPv6 firewall rule and re-enable the adapters it changed.
                    self.hub.disconnect(wait=True)
                except Exception as exc:
                    print(f"quit: graceful disconnect failed: {exc}", file=sys.stderr)
            try:
                self.hub.stop()
            except Exception:
                pass
            if self.window is not None:
                try:
                    self.window.destroy()
                except Exception:
                    pass
                time.sleep(1.5)
            os._exit(0)

        threading.Thread(target=worker, name="vpngate-quit", daemon=True).start()

    def _hide_window(self) -> None:
        self._hidden = True
        try:
            if self.window is not None:
                self.window.hide()
        except Exception:
            pass

    def _show_window(self) -> None:
        self._hidden = False
        try:
            if self.window is not None:
                self.window.show()
                try:
                    self.window.restore()
                except Exception:
                    pass
        except Exception:
            pass

    def _toggle_window(self) -> None:
        if self.window is None:
            return
        if self._hidden:
            self._show_window()
        else:
            self._hide_window()

    # -- notifications ---------------------------------------------------
    def _notify(self, title: str, message: str, kind: str = "info") -> None:
        """One gate for every Windows toast, including the silent setting."""
        if self.tray is None:
            return
        if getattr(self.hub.settings, "silent_notifications", False):
            return
        self.tray.notify(title, message, kind)

    def _on_event(self, event: dict) -> None:
        kind = event.get("type", "")
        text = event.get("text", "")
        self._refresh_tray()
        if self.tray is None:
            return
        severity = {"connected": "info", "disconnected": "info",
                    "switched": "info", "fallback": "warning",
                    "update": "info", "error": "error",
                    "warning": "warning"}.get(kind, "info")
        title = {
            "connected": "VPnGate connected",
            "disconnected": "VPnGate disconnected",
            "switched": "VPnGate switched relay",
            "fallback": "VPnGate changed country",
            "update": "VPnGate update available",
            "error": "VPnGate",
            "warning": "VPnGate",
        }.get(kind, "VPnGate")
        if text:
            self._notify(title, text, severity)

    def _refresh_tray(self) -> None:
        if self.tray is None:
            return
        try:
            status = self.hub.snapshot()["status"]
        except Exception:
            return
        connected = bool(status.get("connected"))
        server = status.get("server") or {}
        if connected:
            place = server.get("country_long") or server.get("country") or "VPN"
            self.tray.set_state("active", f"VPnGate - connected to {place}")
        else:
            self.tray.set_state("idle", "VPnGate - not connected")

    # -- tray menu -------------------------------------------------------
    def _menu(self) -> list:
        snapshot = self.hub.snapshot()
        status = snapshot["status"]
        settings = snapshot["settings"]
        connected = bool(status.get("connected"))
        busy = self.hub.busy()
        server = status.get("server") or {}

        if status.get("state") == "connecting" or busy:
            headline = snapshot.get("op_detail") or "Working ..."
        elif connected and status.get("verified"):
            headline = f"Connected - {server.get('country') or 'VPN'} {server.get('endpoint') or ''}".strip()
        elif connected:
            headline = "Connected (not verified)"
        else:
            headline = "Not connected"

        entries: list = [tray.item(f"VPnGate  |  {headline}", enabled=False)]
        if connected and status.get("adapter_ip"):
            entries.append(tray.item(f"IP  {status['adapter_ip']}", enabled=False))
        entries.append(tray.sep())

        if connected:
            entries.append(tray.item("Disconnect", action=self._menu_disconnect, default=True))
            entries.append(tray.item("Reconnect on a new relay", action=self._menu_reconnect,
                                     enabled=not busy))
        else:
            home = (settings.get("home_country") or "").upper()
            entries.append(tray.item("Connect to fastest relay", action=self._menu_fast,
                                     default=True, enabled=not busy))
            label = f"Connect in {home}" if home else "Connect (any country)"
            entries.append(tray.item(label, action=self._menu_preferred, enabled=not busy))

        entries.append(tray.sep())
        entries.append(tray.item("Quick settings", items=self._quick_settings(settings)))
        entries.append(tray.item("Check for leaks", action=self._menu_leak, enabled=connected))
        entries.append(tray.item("Open log folder", action=lambda: self.hub.open_path("log")))
        entries.append(tray.sep())
        entries.append(tray.item("Open VPnGate", action=self._show_window))
        entries.append(tray.item("Quit", action=self._menu_quit))
        return entries

    def _quick_settings(self, settings: dict) -> list:
        countries = self.hub.known_countries(8)
        home = (settings.get("home_country") or "").upper()
        country_items = [tray.item("Fastest (any country)", checked=not home,
                                   action=lambda: self._set_country(""))]
        shortlist = [{"cc": cc, "name": name, "count": count} for cc, name, count in countries]
        seen = {item["cc"] for item in shortlist}
        if home and home not in seen:
            shortlist.append({"cc": home, "name": home, "count": None})
        for entry in shortlist:
            cc = entry["cc"]
            name = entry["name"] or cc
            suffix = f"  ({entry['count']})" if entry.get("count") else ""
            country_items.append(tray.item(
                f"{name} [{cc}]{suffix}",
                checked=cc == home,
                action=lambda cc=cc: self._set_country(cc),
            ))
        return [
            tray.item("Start with Windows", checked=self.hub.snapshot()["autostart"],
                      action=self._toggle_autostart),
            tray.sep(),
            tray.item("Stay connected (auto-failover)",
                      checked=bool(settings.get("stay_connected", True)),
                      action=self._toggle_watch),
            tray.item("Block IPv6 leaks", checked=bool(settings.get("block_ipv6")),
                      action=self._toggle_ipv6),
            tray.sep(),
            tray.item("Preferred country", items=country_items),
        ]

    def _menu_disconnect(self) -> None:
        if not _confirm_disconnect():
            return
        threading.Thread(target=lambda: self.hub.disconnect(wait=True), daemon=True).start()

    def _menu_fast(self) -> None:
        self.launch_connect(fastest=True)

    def _menu_preferred(self) -> None:
        self.launch_connect()

    def _menu_reconnect(self) -> None:
        def worker():
            self.hub.disconnect(wait=True)
            self.hub.connect(fastest=True, watch=True)

        threading.Thread(target=worker, daemon=True).start()

    def launch_connect(self, *, fastest: bool = False, server: str | None = None) -> None:
        settings = self.hub.settings
        home = (getattr(settings, "home_country", "") or "").upper()
        self.hub.connect(
            server=server,
            country="" if fastest else home,
            fastest=fastest,
            watch=bool(getattr(settings, "stay_connected", True)),
        )
        self._refresh_tray()

    def _menu_leak(self) -> None:
        def worker():
            try:
                report = self.hub.run_leak()
            except Exception as exc:
                self._notify("Leak check failed", str(exc), "error")
                return
            if self.tray is None:
                return
            if report.get("ok"):
                self._notify("No leaks found", "DNS and IPv6 are inside the tunnel.", "info")
            else:
                problems = []
                if report.get("ipv6_leak"):
                    problems.append("IPv6 leaves outside the tunnel")
                if report.get("dns_leak"):
                    problems.append("DNS is not the tunnel's resolver")
                self._notify(
                    "Leak detected",
                    "; ".join(problems) or "Open diagnostics for the report.",
                    "warning",
                )

        threading.Thread(target=worker, daemon=True).start()

    def _menu_quit(self) -> None:
        """Tray Quit: warn, then disconnect gracefully and exit."""
        if not _confirm_quit():
            return
        self._quit(graceful=True)

    # -- quick-setting toggles -------------------------------------------
    def _toggle_autostart(self) -> None:
        ok, detail = self.hub.set_autostart(not self.hub.snapshot()["autostart"])
        self._notify("Start with Windows" if ok else "VPnGate", detail,
                     "info" if ok else "error")

    def _toggle_watch(self) -> None:
        current = bool(getattr(self.hub.settings, "stay_connected", True))
        self.hub.save_settings({"stay_connected": not current})

    def _toggle_ipv6(self) -> None:
        current = bool(self.hub.settings.block_ipv6)
        def worker():
            self.hub.save_settings({"block_ipv6": not current})
            if self.hub.snapshot()["status"].get("connected"):
                self.hub.set_ipv6(not current)
        threading.Thread(target=worker, daemon=True).start()

    def _set_country(self, code: str) -> None:
        self.hub.save_settings({"home_country": code or ""})

    # -- HTTP ------------------------------------------------------------
    def _handle(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        parsed = urlsplit(handler.path)
        path = parsed.path
        if not self._host_ok(handler):
            return self._send(handler, 403, b"forbidden")
        if path.startswith("/api/"):
            if not self._token_ok(handler, parsed):
                return self._send_json(handler, {"ok": False, "error": "unauthorized"}, 403)
            return self._api(handler, method, path, parsed)
        self._static(handler, path, parsed)

    def _host_ok(self, handler: BaseHTTPRequestHandler) -> bool:
        host = (handler.headers.get("Host") or "").strip().lower()
        return host in {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def _token_ok(self, handler: BaseHTTPRequestHandler, parsed) -> bool:
        token = handler.headers.get("X-VPNGate-Token")
        if not token:
            token = (parse_qs(parsed.query).get("t") or [""])[0]
        return bool(token) and secrets.compare_digest(str(token), self.token)

    def _static(self, handler: BaseHTTPRequestHandler, path: str, parsed) -> None:
        name = "index.html" if path in {"/", "/index.html"} else path.lstrip("/")
        if name == "index.html" and not self._token_ok(handler, parsed):
            return self._send(handler, 403, b"open VPnGate from the tray or the Start menu")
        parts = name.split("/")
        if (
            any(part in {"", ".", ".."} for part in parts)
            or "\\" in name
            or len(parts) > 2
            or (len(parts) == 2 and parts[0] != "flags")
        ):
            return self._send(handler, 404, b"not found")
        target = WEB_DIR / name
        if not target.is_file():
            return self._send(handler, 404, b"not found")
        body = target.read_bytes()
        kind = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        handler.send_response(200)
        handler.send_header("Content-Type", kind)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        if kind.startswith("text/html"):
            handler.send_header("Content-Security-Policy", CSP)
            handler.send_header("Referrer-Policy", "no-referrer")
        handler.end_headers()
        handler.wfile.write(body)

    def _api(self, handler: BaseHTTPRequestHandler, method: str, path: str, parsed) -> None:
        query = parse_qs(parsed.query)
        try:
            body = self._read_json(handler) if method == "POST" else {}
        except ValueError:
            return self._send_json(handler, {"ok": False, "error": "invalid JSON body"}, 400)

        hub = self.hub
        try:
            if path == "/api/state":
                return self._send_json(handler, hub.snapshot())
            if path == "/api/ready":
                self._ready.set()
                return self._send_json(handler, {"ok": True})
            if path == "/api/servers":
                def first(key, default=""):
                    return (query.get(key) or [default])[0]

                try:
                    limit = int(first("limit", "300"))
                except ValueError:
                    limit = 300
                payload = hub.servers(
                    country=first("country"),
                    sort=first("sort", "score"),
                    limit=limit,
                    refresh=first("refresh") in {"1", "true", "yes"},
                )
                return self._send_json(handler, {"ok": True, **payload})
            if path == "/api/ping":
                return self._send_json(handler, {"ok": True, **hub.ping(
                    country=body.get("country") or "",
                    top=int(body.get("top") or 24),
                )})
            if path == "/api/connect":
                ok, detail = hub.connect(
                    server=(body.get("server") or "").strip() or None,
                    country=body.get("country") or "",
                    fastest=bool(body.get("fastest")),
                    watch=bool(body.get("watch", True)),
                )
                self._refresh_tray()
                return self._send_json(handler, {"ok": ok, "detail": detail})
            if path == "/api/disconnect":
                ok, detail = hub.disconnect(wait=False)
                return self._send_json(handler, {"ok": ok, "detail": detail})
            if path == "/api/settings":
                ok, detail = hub.save_settings(body.get("patch") or {})
                return self._send_json(handler, {"ok": ok, "detail": detail})
            if path == "/api/autostart":
                ok, detail = hub.set_autostart(bool(body.get("enabled")))
                return self._send_json(handler, {"ok": ok, "detail": detail})
            if path == "/api/ipv6":
                result = hub.set_ipv6(bool(body.get("block")))
                return self._send_json(handler, result)
            if path == "/api/doctor":
                return self._send_json(handler, {"ok": True, **hub.run_doctor()})
            if path == "/api/leak":
                report = hub.run_leak()
                return self._send_json(handler, {"ok": bool(report.get("ok")), **report})
            if path == "/api/logs":
                try:
                    lines = int((query.get("lines") or ["160"])[0])
                except ValueError:
                    lines = 160
                return self._send_json(handler, {"ok": True, "lines": hub.log_tail(lines)})
            if path == "/api/open":
                return self._send_json(handler, {"ok": True, "path": hub.open_path(
                    body.get("what") or "log")})
            if path == "/api/show":
                self._show_window()
                return self._send_json(handler, {"ok": True})
            if path == "/api/countries":
                return self._send_json(handler, {"ok": True, **hub.countries()})
            if path == "/api/update":
                return self._send_json(handler, {"ok": True, **hub.check_for_updates()})
            if path == "/api/open-url":
                return self._send_json(handler, {"ok": True, "url": hub.open_url(
                    body.get("url") or "")})
            if path == "/api/open-update":
                return self._send_json(handler, {"ok": True, "url": hub.open_update()})
            if path == "/api/fastest":
                ok, detail = hub.connect_fastest()
                return self._send_json(handler, {
                    "ok": ok,
                    "detail": detail,
                    "fastest": hub.snapshot().get("fastest"),
                })
            if path == "/api/quit":
                if not body.get("confirm"):
                    return self._send_json(
                        handler, {"ok": False, "detail": "Confirmation required."}, 400
                    )
                self._quit(graceful=True)
                return self._send_json(handler, {"ok": True})
            return self._send_json(handler, {"ok": False, "error": "unknown endpoint"}, 404)
        except Exception as exc:  # report, never take the server down
            return self._send_json(handler, {"ok": False, "error": str(exc)}, 200)

    @staticmethod
    def _read_json(handler: BaseHTTPRequestHandler) -> dict:
        length = int(handler.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = handler.rfile.read(min(length, 1_000_000))
        if not raw:
            return {}
        value = json.loads(raw.decode("utf-8", errors="replace"))
        return value if isinstance(value, dict) else {}

    def _send_json(self, handler, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)

    def _send(self, handler, status: int, body: bytes) -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    # -- self test -------------------------------------------------------
    def _selftest(self, timeout: float = 40.0) -> None:
        """Open, wait for the page to call back, exercise the API, then exit."""
        started = time.time()
        ok = self._ready.wait(timeout)
        print(f"selftest: page_ready={ok}", flush=True)
        import urllib.request

        def call(path: str, payload: dict | None = None) -> dict:
            data = json.dumps(payload).encode() if payload is not None else None
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}{path}",
                data=data,
                headers={"X-VPNGate-Token": self.token,
                         "Content-Type": "application/json"},
                method="POST" if data else "GET",
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))

        try:
            state = call("/api/state")
            print(f"selftest: state_ok={'status' in state} "
                  f"connected={state['status'].get('connected')} "
                  f"traffic_series={len(state['traffic']['rx_series'])}", flush=True)
            static = urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/app.css", timeout=10
            ).read()
            print(f"selftest: css_bytes={len(static)}", flush=True)
            servers = call("/api/servers?limit=1")
            print(f"selftest: servers_ok={servers.get('ok')} "
                  f"total={servers.get('total')}", flush=True)
        except Exception as exc:
            print(f"selftest: API error: {exc}", flush=True)
        print(f"selftest: tray={'up' if self.tray else 'off'} "
              f"elapsed={time.time() - started:.1f}s", flush=True)
        time.sleep(0.3)
        self._quitting = True
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            os._exit(0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vpngate desktop", description="VPnGate desktop app (WebView2 + tray)."
    )
    parser.add_argument("--minimized", action="store_true",
                        help="start in the notification area, window hidden")
    parser.add_argument("--web-only", action="store_true",
                        help="open the UI in the default browser instead of WebView2")
    parser.add_argument("--selftest", action="store_true",
                        help="verify window, page and API, then quit (used by the build)")
    parser.add_argument("--uninstall", action="store_true",
                        help="remove this installation (files, shortcuts, startup entry)")
    parser.add_argument("--yes", action="store_true",
                        help="with --uninstall: no confirmation dialog")
    parser.add_argument("--purge", action="store_true",
                        help="with --uninstall: also delete settings and logs")
    return parser


def main(argv: list[str] | None = None) -> int:
    _prepare_state_dir()
    handle = _prepare_streams()
    _set_dpi_aware()
    _app_user_model_id()
    args = build_parser().parse_args(argv)
    if args.uninstall:
        from . import setup

        return setup.quiet_uninstall() if args.yes else setup.confirm_uninstall(purge=args.purge)
    if not _single_instance():
        print("VPnGate is already running; asked the running copy to show itself.")
        return 0
    try:
        return Desktop(args).run()
    finally:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
