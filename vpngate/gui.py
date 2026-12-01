"""Desktop window for vpngate-autoconnect (Tkinter, standard library only).

One window, four pages behind a fixed sidebar:

* **Overview** - the facts `vpngate status --json` reports, the live tunnel
  traffic rate with a rolling graph, and an activity log tailed from
  `.vpngate/logs/vpngate.log`.
* **Servers** - the feed table with country/sort filters and a latency check
  that probes *every* listed node on its SoftEther port (measured here, exactly
  what `vpngate test` does).
* **Settings** - every key in `vpngate/config.py`, read from and written to
  `.vpngate/config.json`.
* **Diagnostics** - `doctor`, the DNS/IPv6 leak check, and the IPv6 containment
  control.

Connect runs either one-shot or "stay connected", which is the CLI's `--watch`
supervisor: watchdog, blacklist, automatic failover to another node.

Design rules (kept deliberately small so it stays maintainable):

* one palette of ink/slate surfaces, one accent, three semantic colours;
* a 4 px spacing scale and a single card component, so every panel aligns;
* type in three sizes only - page title, section label, body - plus monospace
  for addresses and the log;
* nothing here changes behaviour: all state, workers and handlers below the
  layout are the ones the CLI uses.

Threads never touch Tk directly: workers put events on a queue and the UI drains
it with `after()`, so a slow probe or a 45 s connect cannot freeze the window.
"""

from __future__ import annotations

import contextlib
import io
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import __version__, config, feed, guard, leaks, netutil, probe, select, session, state, traffic
from . import ui as term

# The CLI keeps the status/session helpers; importing them (rather than copying
# them) is what makes `vpngate status` and this window report the same facts.
from .__main__ import _record_session, _session_baseline, _status_snapshot
from .softether import SoftEtherDriver, TunnelError, Verification, doctor
from .state import Blacklist, Log, Store
from .vpncmd import VpncmdError

APP_TITLE = "VPNGate Auto-Connect"

# -- palette ---------------------------------------------------------------
BG = "#0f141a"          # window
SIDEBAR = "#0b1016"     # navigation rail
SURFACE = "#161d26"     # cards
SURFACE_HI = "#1e2732"  # inputs, hover
BORDER = "#242e3a"      # card outlines
BORDER_SOFT = "#1b232d" # separators, grid lines
FG = "#e9eff6"
MUTED = "#8a97a7"
FAINT = "#5f6c7c"
ACCENT = "#3b82f6"
ACCENT_HI = "#5b9bff"
GREEN = "#3fb950"
YELLOW = "#d29922"
RED = "#f85149"
CYAN = "#4cc9d6"

FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

# (background, foreground) for the header pill: tinted, never a loud slab.
STATE_TINTS = {
    "connected": ("#122a1b", "#56d364"),
    "watching": ("#122a1b", "#56d364"),
    "connecting": ("#10262f", "#56c8d8"),
    "unverified": ("#2a2312", "#e3b341"),
    "degraded": ("#2a2312", "#e3b341"),
    "unsupported": ("#2a2312", "#e3b341"),
    "disconnected": ("#251a1d", "#f08c86"),
    "failed": ("#251a1d", "#f08c86"),
}

GRAPH_POINTS = 60
STATUS_INTERVAL = 3.0
CONNECT_POOL = 15  # nodes probed before an auto-connect (the CLI's --top default)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

PAGES = [
    ("status", "Overview"),
    ("servers", "Servers"),
    ("settings", "Settings"),
    ("diagnostics", "Diagnostics"),
]

FACTS = [
    ("state", "State"),
    ("server", "Server"),
    ("country", "Country"),
    ("adapter", "Adapter IP"),
    ("egress", "Egress IP"),
    ("route", "Default route"),
    ("baseline", "Baseline"),
    ("uptime", "Uptime"),
    ("latency", "Latency"),
    ("watchdog", "Watchdog"),
    ("failovers", "Failovers"),
    ("ipv6", "IPv6"),
    ("last_check", "Last check"),
]

SETTING_SECTIONS = [
    ("Selection", [
        ("preferred_countries", "Preferred countries", "list",
         "Used when no country is chosen in the Servers page, e.g. JP, KR. Empty = any."),
        ("exclude_countries", "Excluded countries", "list",
         "Never select these, e.g. RU."),
        ("min_speed_mbps", "Minimum speed (Mbps)", "float",
         "Drop nodes slower than this."),
        ("max_sessions", "Max sessions", "int",
         "Drop crowded nodes above this session count."),
    ]),
    ("Probing", [
        ("probe_timeout", "Probe timeout (s)", "float", "Seconds per TCP probe."),
        ("probe_attempts", "Probe attempts", "int", "Handshakes per node; the fastest wins."),
        ("probe_workers", "Probe workers", "int", "Concurrent probes (24 stays polite)."),
    ]),
    ("Feed", [
        ("feed_ttl", "Feed cache TTL (s)", "int", "How long a cached server list stays fresh."),
        ("request_timeout", "HTTP timeout (s)", "float", "Timeout for a feed request."),
    ]),
    ("Tunnel", [
        ("connect_timeout", "Connect timeout (s)", "float", "Wait for the hub's DHCP lease."),
        ("verify_attempts", "Verify attempts", "int", "Egress checks before declaring failure."),
        ("connect_attempts", "Connect attempts", "int", "Nodes tried per automatic connect."),
    ]),
    ("Failover", [
        ("blacklist_ttl", "Blacklist TTL (s)", "int", "How long a failed node is skipped."),
        ("watchdog_interval", "Watchdog interval (s)", "int", "Seconds between checks while staying connected."),
        ("watchdog_failures", "Watchdog failures", "int", "Consecutive bad checks before switching node."),
        ("refetch_rounds", "Refetch rounds", "int", "Feed refetches once a sweep runs dry."),
    ]),
    ("Leak protection", [
        ("block_ipv6", "Block IPv6 while connected", "bool",
         "One firewall rule stops IPv6 bypassing the tunnel (browsers prefer IPv6). "
         "Asks for Administrator once; reversed on disconnect."),
    ]),
    ("Identity", [
        ("nic_name", "Virtual NIC name", "str", "SoftEther NIC, default VPN."),
        ("account_name", "Account name", "str", "One reusable SoftEther account, retargeted each connect."),
        ("hub", "Virtual hub", "str", "VPNGate."),
        ("username", "Username", "str", "VPNGate's documented public credential."),
        ("password", "Password", "str", "VPNGate's documented public credential."),
        ("vpncmd_path", "vpncmd.exe path", "str",
         "Optional explicit path (or folder); empty = auto-detect the client's own vpncmd."),
    ]),
    ("Verification", [
        ("egress_urls", "Egress URLs", "list",
         "Public-IP endpoints, tried in order."),
    ]),
]


# -- formatting ------------------------------------------------------------


def human_rate(bits_per_second: float) -> str:
    value = max(0.0, float(bits_per_second))
    if value < 1000:
        return f"{value:.0f} bit/s"
    if value < 1_000_000:
        return f"{value / 1000:.1f} kbit/s"
    if value < 1_000_000_000:
        return f"{value / 1e6:.1f} Mbit/s"
    return f"{value / 1e9:.2f} Gbit/s"


def split_rate(text: str) -> tuple[str, str]:
    """'2.7 kbit/s' -> ('2.7', 'kbit/s') so the unit can sit small beside it."""
    if text in ("-", ""):
        return text, ""
    parts = text.rsplit(" ", 1)
    return (parts[0], parts[1]) if len(parts) == 2 else (text, "")


def human_bytes(count: int | float) -> str:
    value = float(max(0, count))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def duration_text(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


def _font(size: int, weight: str = "normal", family: str = FONT_UI) -> tuple:
    return (family, size, weight)


class _NullWriter(io.TextIOBase):
    """Swallow the supervisor's console prints during a GUI watch run."""

    def write(self, text: str) -> int:  # noqa: D401 - io protocol
        return len(text)

    def flush(self) -> None:
        return None


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


# -- the window ------------------------------------------------------------


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = config.load()
        self.store = Store()
        self.log = Log(self.store)
        self.events: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._status_kick = threading.Event()

        self._discovery: feed.Discovery | None = None
        self._servers: list[feed.Server] = []
        self._iid_map: dict[str, feed.Server] = {}
        self._row_index: dict[str, int] = {}
        self._probed: set[str] = set()
        self._selected: feed.Server | None = None
        self._sort_column: str | None = None
        self._sort_desc = False

        self._probe_thread: threading.Thread | None = None
        self._probe_stop = threading.Event()
        self._probe_done = 0
        self._probe_total = 0
        self._probe_reachable = 0

        self._connect_thread: threading.Thread | None = None
        self._watch_thread: threading.Thread | None = None
        self._supervisor: session.Supervisor | None = None
        self._disconnect_thread: threading.Thread | None = None
        self._connecting = False
        self._probing = False

        self._traffic_target: str | None = None
        self._traffic_sample: traffic.Sample | None = None
        self._status_payload: dict | None = None
        # Measured TCP latency per relay IP. The tunnel itself is no place to
        # probe the relay from (its address routes through the tunnel), so the
        # number is kept from the last probe made on the physical path.
        self._latency_by_ip: dict[str, float] = {}
        self._meter = traffic.RateMeter(history=GRAPH_POINTS)
        self._log_pos = 0
        self._last_status_error = ""
        self._closing = False

        self._pages: dict[str, tk.Frame] = {}
        self._nav: dict[str, tuple[tk.Frame, tk.Frame, tk.Button]] = {}
        self._page = "status"

        self._configure_styles()
        self._build()
        self._start_workers()

        path = self.log.path
        try:
            self._log_pos = path.stat().st_size if path.exists() else 0
        except OSError:
            self._log_pos = 0

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(120, self._drain)
        self.root.after(1000, self._tick_log)
        self.root.after(700, self._tick_graph)
        self.log.info(f"ui: window opened (vpngate {__version__}, python {sys.version.split()[0]})")

    # -- theme -----------------------------------------------------------
    def _configure_styles(self) -> None:
        root = self.root
        root.title(f"{APP_TITLE}  v{__version__}")
        root.geometry("1180x800")
        root.minsize(1000, 660)
        root.configure(bg=BG)

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=SURFACE,
                        bordercolor=BORDER, focuscolor=ACCENT, troughcolor=SURFACE,
                        font=_font(9))
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("TButton", background=SURFACE_HI, foreground=FG,
                        bordercolor=SURFACE_HI, focuscolor=SURFACE_HI,
                        padding=(12, 6), relief="flat")
        style.map("TButton",
                  background=[("active", "#27313d"), ("disabled", SURFACE)],
                  foreground=[("disabled", FAINT)])
        style.configure("TCheckbutton", background=SURFACE, foreground=FG,
                        focuscolor=SURFACE)
        style.map("TCheckbutton",
                  background=[("active", SURFACE)],
                  foreground=[("disabled", FAINT)])
        style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE,
                        foreground=FG, rowheight=27, borderwidth=0, relief="flat",
                        font=_font(9))
        style.configure("Treeview.Heading", background=SURFACE, foreground=MUTED,
                        relief="flat", borderwidth=0, padding=(8, 8),
                        font=_font(8, "bold"))
        style.map("Treeview",
                  background=[("selected", "#1d3a5c")],
                  foreground=[("selected", "#ffffff")])
        style.map("Treeview.Heading", background=[("active", SURFACE_HI)])
        style.configure("TEntry", fieldbackground=SURFACE_HI, foreground=FG,
                        insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, padding=6, relief="flat")
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.configure("TCombobox", fieldbackground=SURFACE_HI, background=SURFACE_HI,
                        foreground=FG, arrowcolor=MUTED, bordercolor=BORDER,
                        padding=5, relief="flat")
        style.map("TCombobox",
                  fieldbackground=[("readonly", SURFACE_HI)],
                  foreground=[("readonly", FG)],
                  bordercolor=[("focus", ACCENT)])
        style.configure("Horizontal.TProgressbar", background=ACCENT,
                        troughcolor=SURFACE_HI, bordercolor=SURFACE_HI,
                        lightcolor=ACCENT, darkcolor=ACCENT, thickness=4)
        style.configure("Vertical.TScrollbar", background=SURFACE_HI,
                        troughcolor=BG, arrowcolor=FAINT, bordercolor=BG,
                        width=10, relief="flat")
        style.map("Vertical.TScrollbar", background=[("active", "#2c3745")])
        root.option_add("*TCombobox*Listbox.background", SURFACE_HI)
        root.option_add("*TCombobox*Listbox.foreground", FG)
        root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        root.option_add("*TCombobox*Listbox.borderWidth", 0)

    # -- small components ------------------------------------------------
    def _card(self, parent: tk.Widget, title: str | None = None, *,
              meta: str = "", action: tuple[str, object] | None = None,
              pad: int = 16) -> tuple[tk.Frame, tk.Frame]:
        """A surface panel with an optional uppercase header and body frame."""
        card = tk.Frame(parent, bg=SURFACE, highlightthickness=1,
                        highlightbackground=BORDER, highlightcolor=BORDER)
        if title is not None:
            head = tk.Frame(card, bg=SURFACE)
            head.pack(fill="x", padx=16, pady=(13, 0))
            tk.Label(head, text=title.upper(), bg=SURFACE, fg=MUTED,
                     font=_font(8, "bold")).pack(side="left")
            if action is not None:
                text, command = action
                self._button(head, text, command, "quiet",
                             padx=8, pady=2).pack(side="right")
            elif meta:
                tk.Label(head, text=meta, bg=SURFACE, fg=FAINT,
                         font=_font(8)).pack(side="right")
        body = tk.Frame(card, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=pad, pady=(12 if title else 0, pad))
        return card, body

    def _button(self, parent: tk.Widget, text: str, command, kind: str = "ghost",
                *, padx: int = 14, pady: int = 6) -> tk.Button:
        if kind == "primary":
            bg, fg, hi = ACCENT, "#ffffff", ACCENT_HI
        elif kind == "quiet":
            bg, fg, hi = SURFACE, MUTED, SURFACE_HI
        else:
            bg, fg, hi = SURFACE_HI, FG, "#27313d"
        button = tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg,
            activebackground=hi, activeforeground=fg,
            disabledforeground=FAINT, relief="flat", bd=0, highlightthickness=0,
            font=_font(9, "bold" if kind == "primary" else "normal"),
            padx=padx, pady=pady, cursor="hand2", takefocus=0,
        )
        normal = bg

        def enter(_event=None):
            if str(button["state"]) != "disabled":
                button.configure(bg=hi)

        def leave(_event=None):
            button.configure(bg=normal)

        button.bind("<Enter>", enter)
        button.bind("<Leave>", leave)
        return button

    def _divider(self, parent: tk.Widget, *, pady: tuple[int, int] = (0, 0)) -> tk.Frame:
        line = tk.Frame(parent, bg=BORDER_SOFT, height=1)
        line.pack(fill="x", pady=pady)
        return line

    # -- layout ----------------------------------------------------------
    def _build(self) -> None:
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        shell = tk.Frame(root, bg=BG)
        shell.grid(row=0, column=0, sticky="nsew")
        shell.columnconfigure(1, weight=1)
        shell.rowconfigure(0, weight=1)

        self._build_sidebar(shell)

        main = tk.Frame(shell, bg=BG)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        self._build_header(main)

        self.content = tk.Frame(main, bg=BG)
        self.content.grid(row=1, column=0, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)

        self._build_status_tab()
        self._build_servers_tab()
        self._build_settings_tab()
        self._build_diagnostics_tab()
        self._show_page("status")

        self._build_statusbar(main)

    def _build_sidebar(self, shell: tk.Widget) -> None:
        shell.columnconfigure(0, minsize=212)
        rail = tk.Frame(shell, bg=SIDEBAR, width=212,
                        highlightthickness=1, highlightbackground=BORDER_SOFT)
        rail.grid(row=0, column=0, sticky="nsw")
        rail.pack_propagate(False)

        brand = tk.Frame(rail, bg=SIDEBAR)
        brand.pack(fill="x", padx=18, pady=(22, 24))
        mark = tk.Label(brand, text="V", bg=ACCENT, fg="#ffffff",
                        font=_font(13, "bold"), width=2, pady=4)
        mark.pack(side="left")
        names = tk.Frame(brand, bg=SIDEBAR)
        names.pack(side="left", padx=(10, 0))
        tk.Label(names, text="VPNGate", bg=SIDEBAR, fg=FG,
                 font=_font(12, "bold")).pack(anchor="w")
        tk.Label(names, text="auto-connect", bg=SIDEBAR, fg=FAINT,
                 font=_font(8)).pack(anchor="w")

        for key, label in PAGES:
            row = tk.Frame(rail, bg=SIDEBAR)
            row.pack(fill="x", pady=1)
            bar = tk.Frame(row, bg=SIDEBAR, width=3)
            bar.pack(side="left", fill="y")
            button = tk.Button(
                row, text=label, command=lambda k=key: self._show_page(k),
                bg=SIDEBAR, fg=MUTED, activebackground=SURFACE,
                activeforeground=FG, relief="flat", bd=0, anchor="w",
                padx=16, pady=9, font=_font(10), cursor="hand2",
                highlightthickness=0, takefocus=0,
            )
            button.pack(side="left", fill="x", expand=True)
            button.bind("<Enter>", lambda _e, b=button, k=key: self._nav_hover(k, True))
            button.bind("<Leave>", lambda _e, b=button, k=key: self._nav_hover(k, False))
            self._nav[key] = (row, bar, button)

        foot = tk.Frame(rail, bg=SIDEBAR)
        foot.pack(side="bottom", fill="x", padx=18, pady=18)
        self._divider(foot, pady=(0, 12))
        tk.Label(foot, text=f"vpngate {__version__}", bg=SIDEBAR, fg=FAINT,
                 font=_font(8), anchor="w").pack(fill="x")
        admin = "administrator" if netutil.is_admin() else "standard user \u00b7 UAC for IPv6"
        tk.Label(foot, text=admin, bg=SIDEBAR, fg=FAINT, font=_font(8),
                 anchor="w").pack(fill="x", pady=(2, 0))

    def _nav_hover(self, key: str, inside: bool) -> None:
        if key == self._page:
            return
        _row, _bar, button = self._nav[key]
        button.configure(bg=SURFACE if inside else SIDEBAR,
                         fg=FG if inside else MUTED)

    def _show_page(self, key: str) -> None:
        if key not in self._pages:
            return
        self._page = key
        self._pages[key].tkraise()
        for name, (_row, bar, button) in self._nav.items():
            active = name == key
            bar.configure(bg=ACCENT if active else SIDEBAR)
            button.configure(bg=SURFACE if active else SIDEBAR,
                             fg=FG if active else MUTED)
        for name, label in PAGES:
            if name == key:
                self.page_title.configure(text=label)
                break

    def _build_header(self, main: tk.Widget) -> None:
        header = tk.Frame(main, bg=BG)
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(18, 14))
        header.columnconfigure(1, weight=1)

        self.badge = tk.Label(header, text="DISCONNECTED", bg="#251a1d", fg="#f08c86",
                              font=_font(8, "bold"), padx=11, pady=4)
        self.badge.grid(row=0, column=0, sticky="w")

        titles = tk.Frame(header, bg=BG)
        titles.grid(row=0, column=1, sticky="w", padx=(14, 14))
        self.page_title = tk.Label(titles, text="Overview", bg=BG, fg=FG,
                                   font=_font(15, "bold"), anchor="w")
        self.page_title.pack(anchor="w")
        self.headline = tk.Label(titles, text="Not connected", bg=BG, fg=MUTED,
                                 font=_font(9), anchor="w")
        self.headline.pack(anchor="w", pady=(1, 0))

        buttons = tk.Frame(header, bg=BG)
        buttons.grid(row=0, column=2, sticky="e")
        self.btn_connect = self._button(buttons, "Connect", self.on_connect,
                                        "primary", padx=18, pady=7)
        self.btn_connect.pack(side="left", padx=(0, 8))
        self.btn_disconnect = self._button(buttons, "Disconnect", self.on_disconnect,
                                           "ghost")
        self.btn_disconnect.pack(side="left", padx=(0, 16))
        self.watch_var = tk.BooleanVar(value=True)
        self.watch_check = tk.Checkbutton(
            buttons, text="Stay connected", variable=self.watch_var,
            command=self._update_buttons, bg=BG, fg=MUTED, activebackground=BG,
            activeforeground=FG, selectcolor=SURFACE_HI, relief="flat", bd=0,
            font=_font(9), cursor="hand2", highlightthickness=0, takefocus=0,
        )
        self.watch_check.pack(side="left")

    def _build_statusbar(self, main: tk.Widget) -> None:
        bar = tk.Frame(main, bg=SIDEBAR, highlightthickness=1,
                       highlightbackground=BORDER_SOFT)
        bar.grid(row=2, column=0, sticky="ew")
        tk.Label(bar, text="\u25cf", bg=SIDEBAR, fg=ACCENT, font=_font(7)).pack(
            side="left", padx=(20, 8), pady=7)
        self.status_var = tk.StringVar(value="ready")
        tk.Label(bar, textvariable=self.status_var, bg=SIDEBAR, fg=MUTED,
                 anchor="w", font=_font(8)).pack(side="left", fill="x", expand=True)
        tk.Label(bar, text=f"python {sys.version.split()[0]}", bg=SIDEBAR, fg=FAINT,
                 font=_font(8)).pack(side="right", padx=20)

    def _page_frame(self, key: str) -> tk.Frame:
        frame = tk.Frame(self.content, bg=BG)
        frame.grid(row=0, column=0, sticky="nsew", padx=24, pady=(0, 16))
        self._pages[key] = frame
        return frame

    # -- overview page ---------------------------------------------------
    def _build_status_tab(self) -> None:
        tab = self._page_frame("status")
        tab.columnconfigure(0, weight=4, uniform="cols")
        tab.columnconfigure(1, weight=5, uniform="cols")
        tab.rowconfigure(1, weight=1)

        card, body = self._card(tab, "Connection", meta="read from the OS")
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=(0, 10))
        body.columnconfigure(0, weight=1, uniform="facts")
        body.columnconfigure(2, weight=1, uniform="facts")
        body.rowconfigure(0, weight=1)
        self.fact_vars: dict[str, tk.StringVar] = {}
        # Two compact columns of key/value pairs: a status list, not a form.
        split = (len(FACTS) + 1) // 2
        for index, (key, label) in enumerate(FACTS):
            group, row = divmod(index, split)
            column = group * 2
            cell = tk.Frame(body, bg=SURFACE)
            cell.grid(row=0, column=column, columnspan=2, sticky="nsew",
                      padx=(0, 0) if group == 0 else (24, 0))
            cell.columnconfigure(1, weight=1)
            cell.rowconfigure(row * 2, weight=1)
            if row:
                tk.Frame(cell, bg=BORDER_SOFT, height=1).grid(
                    row=row * 2 - 1, column=0, columnspan=2, sticky="ew")
            tk.Label(cell, text=label, bg=SURFACE, fg=MUTED, anchor="w",
                     font=_font(9)).grid(row=row * 2, column=0, sticky="w",
                                         padx=(0, 14), pady=4)
            var = tk.StringVar(value="-")
            mono = key in ("server", "adapter", "egress", "baseline", "route")
            tk.Label(cell, textvariable=var, bg=SURFACE, fg=FG, anchor="w",
                     justify="left", wraplength=200,
                     font=_font(9, family=FONT_MONO) if mono else _font(9)).grid(
                row=row * 2, column=1, sticky="w", pady=4)
            self.fact_vars[key] = var

        card, box = self._card(tab, "Traffic")
        card.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=(0, 10))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(3, weight=1)

        self.traffic_iface = tk.Label(box, text="-", bg=SURFACE, fg=FAINT,
                                      font=_font(8), anchor="e")
        self.traffic_iface.grid(row=0, column=0, sticky="e")

        rates = tk.Frame(box, bg=SURFACE)
        rates.grid(row=1, column=0, sticky="w", pady=(2, 0))
        rates.columnconfigure(0, weight=1)
        rates.columnconfigure(1, weight=1)

        def rate_column(column: int, arrow: str, label: str, color: str):
            cell = tk.Frame(rates, bg=SURFACE)
            cell.grid(row=0, column=column, sticky="w", padx=(0, 40))
            tk.Label(cell, text=f"{arrow}  {label}", bg=SURFACE, fg=MUTED,
                     font=_font(8)).pack(anchor="w")
            line = tk.Frame(cell, bg=SURFACE)
            line.pack(anchor="w")
            value = tk.Label(line, text="0", bg=SURFACE, fg=color,
                             font=_font(20, "bold"))
            value.pack(side="left")
            unit = tk.Label(line, text="bit/s", bg=SURFACE, fg=color,
                            font=_font(8), anchor="s")
            unit.pack(side="left", padx=(5, 0), pady=(0, 4))
            return value, unit

        self.traffic_in, self.traffic_in_unit = rate_column(0, "\u2193", "download", GREEN)
        self.traffic_out, self.traffic_out_unit = rate_column(1, "\u2191", "upload", CYAN)

        self.traffic_totals = tk.Label(box, text="session 0 B in \u00b7 0 B out",
                                       bg=SURFACE, fg=MUTED, font=_font(8), anchor="w")
        self.traffic_totals.grid(row=2, column=0, sticky="w", pady=(6, 8))

        self.graph = tk.Canvas(box, bg=SURFACE, highlightthickness=0, height=168)
        self.graph.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        self.graph.bind("<Configure>", lambda _event: self._draw_graph())

        card, logbox = self._card(tab, "Activity",
                                  action=("Open log", self.open_log), pad=0)
        card.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=0, pady=(4, 0))
        logbox.columnconfigure(0, weight=1)
        logbox.rowconfigure(0, weight=1)

        self.log_text = tk.Text(logbox, height=8, bg=BG, fg="#c6d2df",
                                insertbackground=FG, relief="flat", wrap="none",
                                font=_font(9, family=FONT_MONO), padx=14, pady=10,
                                bd=0, highlightthickness=0,
                                selectbackground="#1d3a5c")
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=(0, 1))
        scroll = ttk.Scrollbar(logbox, orient="vertical", command=self.log_text.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 6), pady=(0, 6))
        self.log_text.configure(yscrollcommand=scroll.set, state="disabled")
        self.log_text.tag_configure("warn", foreground=YELLOW)
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("ok", foreground=GREEN)

    # -- servers page ----------------------------------------------------
    def _build_servers_tab(self) -> None:
        tab = self._page_frame("servers")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)

        card, body = self._card(tab, "Filters")
        card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        row = tk.Frame(body, bg=SURFACE)
        row.pack(fill="x")

        tk.Label(row, text="Country", bg=SURFACE, fg=MUTED,
                 font=_font(8, "bold")).pack(side="left", padx=(0, 8))
        self.country_var = tk.StringVar(value="Any")
        self.country_box = ttk.Combobox(row, textvariable=self.country_var,
                                        values=["Any"], width=16, state="readonly")
        self.country_box.pack(side="left", padx=(0, 20))
        self.country_box.bind("<<ComboboxSelected>>", lambda _e: self.apply_filter())

        tk.Label(row, text="Sort", bg=SURFACE, fg=MUTED,
                 font=_font(8, "bold")).pack(side="left", padx=(0, 8))
        self.sort_var = tk.StringVar(value="score")
        sort_box = ttk.Combobox(row, textvariable=self.sort_var, width=10,
                                state="readonly",
                                values=["score", "latency", "sessions", "speed"])
        sort_box.pack(side="left", padx=(0, 20))
        sort_box.bind("<<ComboboxSelected>>", lambda _e: self.on_sort_change())

        self.btn_connect_selected = self._button(row, "Connect selected",
                                                 self.on_connect_selected,
                                                 "primary", padx=16)
        self.btn_connect_selected.pack(side="right")
        self.btn_ping = self._button(row, "Ping all nodes", self.on_ping)
        self.btn_ping.pack(side="right", padx=(0, 8))
        self.btn_refresh = self._button(row, "Refresh feed", self.refresh_feed)
        self.btn_refresh.pack(side="right", padx=(0, 8))

        self.server_note_var = tk.StringVar(
            value="Latency is measured here: the fastest of N TCP handshakes to each "
                  "node's SoftEther port. Double-click a row to connect to it.")
        tk.Label(tab, textvariable=self.server_note_var, bg=BG, fg=FAINT, anchor="w",
                 font=_font(8)).grid(row=1, column=0, sticky="ew", pady=(0, 8))

        card, holder = self._card(tab, "Nodes", pad=0)
        card.grid(row=2, column=0, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)

        columns = ("#", "endpoint", "cc", "country", "latency", "ping", "speed",
                   "sessions", "score", "state")
        self.tree = ttk.Treeview(holder, columns=columns, show="headings",
                                 selectmode="browse")
        widths = {"#": 40, "endpoint": 170, "cc": 48, "country": 170, "latency": 90,
                  "ping": 70, "speed": 95, "sessions": 80, "score": 95, "state": 110}
        anchors = {"#": "e", "latency": "e", "ping": "e", "speed": "e",
                   "sessions": "e", "score": "e"}
        for column in columns:
            if column == "#":
                self.tree.heading(column, text=column)
            else:
                self.tree.heading(column, text=column.upper(),
                                  command=lambda col=column: self.sort_by_column(col))
            self.tree.column(column, width=widths[column], anchor=anchors.get(column, "w"),
                             stretch=column in ("country", "endpoint"))
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=(0, 1))
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 6), pady=(0, 6))
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.tag_configure("even", background=SURFACE)
        self.tree.tag_configure("odd", background="#131a23")
        self.tree.tag_configure("fast", foreground=GREEN)
        self.tree.tag_configure("mid", foreground=FG)
        self.tree.tag_configure("slow", foreground=YELLOW)
        self.tree.tag_configure("unreachable", foreground=RED)
        self.tree.tag_configure("off", foreground=FAINT)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", lambda _e: self.on_connect_selected())
        self._update_headings()

        progress = tk.Frame(tab, bg=BG)
        progress.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.progress = ttk.Progressbar(progress, mode="determinate", maximum=1, value=0)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 14))
        self.probe_label_var = tk.StringVar(value="no latency test run yet")
        tk.Label(progress, textvariable=self.probe_label_var, bg=BG, fg=FAINT,
                 font=_font(8)).pack(side="right")

    # -- settings page ---------------------------------------------------
    def _build_settings_tab(self) -> None:
        tab = self._page_frame("settings")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        canvas = tk.Canvas(tab, bg=BG, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(6, 0))
        canvas.configure(yscrollcommand=scroll.set)

        inner = tk.Frame(canvas, bg=BG)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda event: canvas.itemconfigure(window, width=event.width))
        canvas.bind("<Enter>", lambda _e: canvas.bind_all("<MouseWheel>", self._wheel))
        canvas.bind("<Leave>", lambda _e: canvas.unbind_all("<MouseWheel>"))
        self._settings_canvas = canvas
        self._settings_inner = inner

        self.setting_widgets: dict[str, tuple[tk.Variable, str]] = {}
        for section, items in SETTING_SECTIONS:
            card, body = self._card(inner, section)
            card.pack(fill="x", pady=(0, 10))
            body.columnconfigure(0, minsize=250)
            body.columnconfigure(1, weight=1)
            for index, (field, label, kind, help_text) in enumerate(items):
                value = getattr(self.settings, field)
                if kind == "bool":
                    var: tk.Variable = tk.BooleanVar(value=bool(value))
                    widget: tk.Widget = ttk.Checkbutton(
                        body, text="enabled", variable=var, style="TCheckbutton",
                        cursor="hand2")
                elif kind == "list":
                    var = tk.StringVar(value=", ".join(value or []))
                    widget = ttk.Entry(body, textvariable=var, width=52)
                else:
                    var = tk.StringVar(value="" if value is None else str(value))
                    widget = ttk.Entry(body, textvariable=var, width=30)
                tk.Label(body, text=label, bg=SURFACE, fg=FG, anchor="w",
                         font=_font(9)).grid(row=index * 2, column=0, sticky="w",
                                             pady=(10 if index else 2, 0))
                widget.grid(row=index * 2, column=1, sticky="w",
                            pady=(10 if index else 2, 0))
                tk.Label(body, text=help_text, bg=SURFACE, fg=FAINT, anchor="w",
                         justify="left", wraplength=820, font=_font(8)).grid(
                    row=index * 2 + 1, column=1, sticky="w", pady=(2, 0))
                self.setting_widgets[field] = (var, kind)

        actions = tk.Frame(inner, bg=BG)
        actions.pack(fill="x", pady=(6, 16))
        self._button(actions, "Save settings", self.save_settings, "primary",
                     padx=18).pack(side="left", padx=(0, 8))
        self._button(actions, "Reload", self.reload_settings).pack(
            side="left", padx=(0, 8))
        self._button(actions, "Restore defaults", self.default_settings).pack(
            side="left", padx=(0, 16))
        tk.Label(actions, text=str(self.settings.config_path), bg=BG, fg=FAINT,
                 font=_font(8, family=FONT_MONO)).pack(side="left")

    def _wheel(self, event: tk.Event) -> None:
        try:
            self._settings_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    # -- diagnostics page ------------------------------------------------
    def _build_diagnostics_tab(self) -> None:
        tab = self._page_frame("diagnostics")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        card, body = self._card(tab, "Checks")
        card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        row = tk.Frame(body, bg=SURFACE)
        row.pack(fill="x")
        self._button(row, "Run doctor", self.run_doctor, "primary", padx=16).pack(
            side="left", padx=(0, 8))
        self._button(row, "Leak check", self.run_leak).pack(side="left", padx=(0, 8))
        self._button(row, "Block IPv6", self.on_block_ipv6).pack(side="left",
                                                                 padx=(0, 8))
        self._button(row, "Unblock IPv6", self.on_unblock_ipv6).pack(side="left")
        self.admin_var = tk.StringVar(
            value="elevated" if netutil.is_admin()
            else "not elevated \u00b7 UAC needed for IPv6 changes")
        tk.Label(row, textvariable=self.admin_var, bg=SURFACE, fg=FAINT,
                 font=_font(8)).pack(side="right")

        card, holder = self._card(tab, "Report", pad=0)
        card.grid(row=1, column=0, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.diag_text = tk.Text(holder, bg=BG, fg="#c6d2df", relief="flat",
                                 wrap="word", font=_font(9, family=FONT_MONO),
                                 padx=14, pady=12, bd=0, highlightthickness=0,
                                 selectbackground="#1d3a5c")
        self.diag_text.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=(0, 1))
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.diag_text.yview)
        scroll.grid(row=0, column=1, sticky="ns", padx=(0, 6), pady=(0, 6))
        self.diag_text.configure(yscrollcommand=scroll.set, state="disabled")
        self.diag_text.tag_configure("ok", foreground=GREEN)
        self.diag_text.tag_configure("warn", foreground=YELLOW)
        self.diag_text.tag_configure("fail", foreground=RED)
        self.diag_text.tag_configure("muted", foreground=MUTED)
        self.diag_text.tag_configure("title", foreground=CYAN,
                                     font=_font(10, "bold", FONT_MONO))

    # -- workers ---------------------------------------------------------
    def _start_workers(self) -> None:
        self._status_thread = threading.Thread(target=self._status_worker, daemon=True,
                                               name="vpngate-status")
        self._status_thread.start()
        self._traffic_thread = threading.Thread(target=self._traffic_worker, daemon=True,
                                                name="vpngate-traffic")
        self._traffic_thread.start()

    def _status_worker(self) -> None:
        while not self._stop.is_set():
            try:
                payload, _session, verification, uptime, connected = _status_snapshot(
                    self.settings, self.store, self.log
                )
            except VpncmdError as exc:
                payload, verification, uptime, connected = self._degraded_status(str(exc))
            except Exception as exc:  # a status poll must never kill the worker
                payload, verification, uptime, connected = self._degraded_status(
                    f"{type(exc).__name__}: {exc}"
                )
            if not self._stop.is_set():
                self.events.put(("status", (payload, verification, uptime, connected)))
            self._status_kick.wait(STATUS_INTERVAL)
            self._status_kick.clear()

    def _degraded_status(self, reason: str):
        """Status without a working SoftEther client: still show what we can read."""
        record = state.load_session(self.store) or {}
        try:
            egress, _url = netutil.egress_ip(self.settings.egress_urls, timeout=2.0)
        except (OSError, ValueError):
            egress = None
        server = None
        if record.get("ip"):
            server = {
                "ip": record.get("ip"),
                "port": record.get("port"),
                "country": record.get("country_short"),
                "endpoint": f"{record.get('ip')}:{record.get('port')}",
            }
        try:
            route = netutil.default_route_alias(timeout=8.0)
        except (OSError, ValueError):
            route = None
        payload = {
            "connected": False,
            "verified": False,
            "uptime_seconds": None,
            "server": server,
            "adapter_ip": None,
            "egress_ip": egress,
            "baseline_ip": record.get("baseline_ip"),
            "egress_matches_server": False,
            "default_route": route,
            "watching": False,
            "failovers": None,
            "last_check": None,
            "ipv6_blocked": record.get("ipv6_blocked") or [],
            "ipv6_contained": guard.rule_present(),
            "watchdog": None,
            "error": reason,
        }
        verification = Verification(nic_name=self.settings.nic_name, egress_ip=egress,
                                    baseline_ip=record.get("baseline_ip"))
        return payload, verification, None, False

    def _traffic_worker(self) -> None:
        while not self._stop.is_set():
            alias = self._traffic_target
            counters = None
            if alias:
                try:
                    counters = traffic.read_counters(alias)
                except Exception:
                    counters = None
            sample = self._meter.update(counters, interface=alias)
            if not self._stop.is_set():
                self.events.put(("traffic", sample))
            self._stop.wait(1.0)

    # -- event pump ------------------------------------------------------
    def _drain(self) -> None:
        if self._closing:
            return
        handlers = {
            "status": self._on_status,
            "traffic": self._on_traffic,
            "servers": self._on_servers,
            "feed_error": self._on_feed_error,
            "probe_result": self._on_probe_result,
            "probe_done": self._on_probe_done,
            "probe_error": self._on_probe_error,
            "connect_result": self._on_connect_result,
            "disconnect_done": self._on_disconnect_done,
            "watch_stopped": self._on_watch_stopped,
            "doctor": self._on_doctor,
            "leak": self._on_leak,
            "diag_text": self._on_diag_text,
            "alert": self._on_alert,
            "latency": self._on_latency,
        }
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            handler = handlers.get(kind)
            if handler is None:
                continue
            try:
                handler(payload)
            except tk.TclError:
                pass
            except Exception as exc:  # never let a handler take the window down
                self.log.error(f"ui: {kind} handler failed: {type(exc).__name__}: {exc}")
        try:
            self.root.after(120, self._drain)
        except tk.TclError:
            pass

    def _kick_status(self) -> None:
        self._status_kick.set()

    # -- status handlers -------------------------------------------------
    def _on_status(self, data) -> None:
        payload, verification, uptime, connected = data
        self._status_payload = payload
        error = payload.get("error") or ""
        if error and error != self._last_status_error:
            self._last_status_error = error
            self.log.warn(f"ui: status unavailable: {error}")
        watching = bool(payload.get("watching")) and self._watch_alive()

        if error:
            name = "unsupported"
        elif connected and payload.get("verified"):
            name = "watching" if watching else "connected"
        elif connected:
            name = "unverified"
        elif self._connecting:
            name = "connecting"
        else:
            name = "disconnected"
        self._set_badge(name)

        server = payload.get("server") or {}
        endpoint = server.get("endpoint")
        if endpoint and "None" not in str(endpoint):
            self.headline.configure(text=f"{server.get('country') or '??'}    {endpoint}")
        elif error:
            self.headline.configure(text="SoftEther client unavailable")
        else:
            self.headline.configure(text="Not connected")

        facts = self.fact_vars
        facts["state"].set(name.upper())
        facts["server"].set(str(endpoint) if endpoint else "-")
        facts["country"].set(str(server.get("country") or "-"))
        facts["adapter"].set(payload.get("adapter_ip") or "-")
        facts["egress"].set(payload.get("egress_ip") or "-")
        facts["route"].set(payload.get("default_route") or "-")
        facts["baseline"].set(payload.get("baseline_ip") or "-")
        facts["uptime"].set(duration_text(uptime))
        latency = self._latency_by_ip.get(str(server.get("ip"))) if server.get("ip") else None
        facts["latency"].set(f"{latency:.0f} ms" if latency is not None else "-")
        watchdog = payload.get("watchdog")
        if watchdog:
            facts["watchdog"].set(f"running \u00b7 pid {watchdog.get('pid')}")
        elif payload.get("watching"):
            facts["watchdog"].set("stopped")
        else:
            facts["watchdog"].set("-")
        facts["failovers"].set(str(payload.get("failovers")) if payload.get("failovers") is not None else "0")
        blocked = payload.get("ipv6_blocked") or []
        if payload.get("ipv6_contained"):
            facts["ipv6"].set("contained (firewall)")
        elif blocked:
            facts["ipv6"].set(f"disabled on {', '.join(blocked)}")
        else:
            facts["ipv6"].set("not contained")
        last = payload.get("last_check")
        facts["last_check"].set(
            time.strftime("%H:%M:%S", time.localtime(float(last))) if last else "-"
        )

        self._traffic_target = (
            self.settings.nic_name if connected
            else payload.get("default_route") or self._traffic_target
        )
        self._update_buttons()

    def _set_badge(self, name: str) -> None:
        tint, ink = STATE_TINTS.get(name, (SURFACE_HI, MUTED))
        self.badge.configure(text=f"\u25cf  {name.upper()}", bg=tint, fg=ink)

    def _on_traffic(self, sample: traffic.Sample) -> None:
        self._traffic_sample = sample
        if not sample.available:
            for value, unit in ((self.traffic_in, self.traffic_in_unit),
                                (self.traffic_out, self.traffic_out_unit)):
                value.configure(text="-")
                unit.configure(text="")
            self.traffic_totals.configure(
                text="waiting for an adapter" if sample.interface is None
                else "no byte counters on this platform"
            )
            self.traffic_iface.configure(text="-")
            return
        for rate, value, unit in (
            (sample.rx_bps, self.traffic_in, self.traffic_in_unit),
            (sample.tx_bps, self.traffic_out, self.traffic_out_unit),
        ):
            number, suffix = split_rate(human_rate(rate))
            value.configure(text=number)
            unit.configure(text=suffix)
        self.traffic_totals.configure(
            text=f"session {human_bytes(sample.rx_total)} in \u00b7 "
                 f"{human_bytes(sample.tx_total)} out"
        )
        self.traffic_iface.configure(text=sample.interface or "-")

    def _tick_graph(self) -> None:
        if self._closing:
            return
        self._draw_graph()
        try:
            self.root.after(700, self._tick_graph)
        except tk.TclError:
            pass

    def _draw_graph(self) -> None:
        canvas = self.graph
        try:
            width = max(150, canvas.winfo_width())
            height = max(90, canvas.winfo_height())
        except tk.TclError:
            return
        canvas.delete("all")
        top, bottom = 18, height - 6
        plot = max(10, bottom - top)
        for index in range(1, 4):
            y = top + plot * index / 4
            canvas.create_line(0, y, width, y, fill=BORDER_SOFT)
        canvas.create_line(0, bottom, width, bottom, fill=BORDER)
        sample = self._traffic_sample
        if sample is None or not sample.available:
            canvas.create_text(width / 2, height / 2, text="waiting for counters",
                               fill=FAINT, font=_font(9))
            return
        down = sample.rx_series[-GRAPH_POINTS:]
        up = sample.tx_series[-GRAPH_POINTS:]
        peak = max([1000.0, *down, *up])
        step = width / max(1, GRAPH_POINTS - 1)

        def points(series: list[float]) -> list[float]:
            offset = GRAPH_POINTS - len(series)
            flat: list[float] = []
            for index, value in enumerate(series):
                x = (offset + index) * step
                y = bottom - (value / peak) * plot
                flat.extend([x, y])
            return flat

        down_points = points(down)
        if len(down_points) >= 4:
            area = [down_points[0], bottom, *down_points,
                    down_points[-2], bottom]
            canvas.create_polygon(*area, fill="#13291d", outline="")
            canvas.create_line(*down_points, fill=GREEN, width=2, smooth=True)
            x, y = down_points[-2], down_points[-1]
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=GREEN, outline="")
        up_points = points(up)
        if len(up_points) >= 4:
            canvas.create_line(*up_points, fill=CYAN, width=2, smooth=True)
            x, y = up_points[-2], up_points[-1]
            canvas.create_oval(x - 2.5, y - 2.5, x + 2.5, y + 2.5,
                               fill=CYAN, outline="")
        canvas.create_text(2, 2, anchor="nw", fill=FAINT, font=_font(8),
                           text=f"peak {human_rate(peak)}")
        canvas.create_text(width - 2, 2, anchor="ne", fill=FAINT, font=_font(8),
                           text="last 60 s")

    # -- log tail --------------------------------------------------------
    def _tick_log(self) -> None:
        if self._closing:
            return
        try:
            path = self.log.path
            if path.exists():
                size = path.stat().st_size
                if size < self._log_pos:
                    self._log_pos = 0
                if size > self._log_pos:
                    with path.open("r", encoding="utf-8", errors="replace") as handle:
                        handle.seek(self._log_pos)
                        chunk = handle.read()
                        self._log_pos = handle.tell()
                    for line in chunk.splitlines():
                        text = _strip_ansi(line)
                        if not text.strip():
                            continue
                        tag = "error" if " ERROR " in text else "warn" if " WARN " in text else None
                        self._append_log(text, tag)
        except OSError:
            pass
        try:
            self.root.after(1000, self._tick_log)
        except tk.TclError:
            pass

    def _append_log(self, text: str, tag: str | None = None) -> None:
        widget = self.log_text
        widget.configure(state="normal")
        widget.insert("end", text + "\n", tag or ())
        lines = int(widget.index("end-1c").split(".")[0])
        if lines > 2000:
            widget.delete("1.0", "500.0")
        widget.see("end")
        widget.configure(state="disabled")

    def open_log(self) -> None:
        try:
            os.startfile(str(self.log.path))  # type: ignore[attr-defined]
        except (AttributeError, OSError) as exc:
            messagebox.showerror("Cannot open the log", str(exc))

    # -- servers ---------------------------------------------------------
    def _country_filter(self) -> list[str]:
        value = (self.country_var.get() or "").strip()
        if not value or value.lower() == "any":
            return []
        return [value.split()[0].upper()]

    def _filtered(self, servers: list[feed.Server]) -> list[feed.Server]:
        settings = self.settings
        return select.filter_servers(
            servers,
            countries=self._country_filter(),
            exclude=settings.exclude_countries,
            min_speed_mbps=settings.min_speed_mbps,
            max_sessions=settings.max_sessions,
        )

    def refresh_feed(self, force: bool = False) -> None:
        settings = self.settings
        self.status_var.set("fetching the VPNGate feed ...")
        self.log.info("ui: refreshing the feed")

        def worker() -> None:
            try:
                discovery = feed.discover(settings, force=force, store=self.store,
                                          log=self.log)
                self.events.put(("servers", discovery))
            except feed.FeedError as exc:
                self.events.put(("feed_error", str(exc)))
            except Exception as exc:
                self.events.put(("feed_error", f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=worker, daemon=True, name="vpngate-feed").start()

    def apply_filter(self) -> None:
        if self._discovery is None:
            self.refresh_feed()
            return
        self._render_servers(self._filtered(self._discovery.servers))

    def sort_by_column(self, column: str) -> None:
        """Sort by a column heading; a second click on the same heading reverses it."""
        if column == self._sort_column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = column
            self._sort_desc = False
        mapping = {"latency": "latency", "speed": "speed", "sessions": "sessions",
                   "score": "score"}
        if column in mapping:
            self.sort_var.set(mapping[column])
        self._update_headings()
        self.apply_filter()

    def on_sort_change(self) -> None:
        """The Sort dropdown takes over; drop any column sort."""
        self._sort_column = None
        self._sort_desc = False
        self._update_headings()
        self.apply_filter()

    def _update_headings(self) -> None:
        for column in self.tree["columns"]:
            label = "#" if column == "#" else column.upper()
            if column == self._sort_column:
                label += " \u25bc" if self._sort_desc else " \u25b2"
            self.tree.heading(column, text=label)

    def _on_servers(self, discovery: feed.Discovery) -> None:
        self._discovery = discovery
        countries = discovery.countries()
        values = ["Any"] + [f"{code} ({count})" for code, count in countries.items()]
        self.country_box.configure(values=values)
        if self.country_var.get() not in values:
            self.country_var.set("Any")
        with_port = sum(1 for server in discovery.servers if server.port_known)
        self.status_var.set(
            f"feed {discovery.source}, {int(discovery.age)}s old \u00b7 "
            f"{len(discovery.servers)} nodes \u00b7 {with_port} with a SoftEther port "
            f"\u00b7 {len(countries)} countries"
        )
        for warning in discovery.warnings:
            self.log.warn(f"feed: {warning}")
        self._render_servers(self._filtered(discovery.servers))

    def _on_feed_error(self, message: str) -> None:
        self.status_var.set("feed unavailable")
        self.log.error(f"ui: feed error: {message}")
        messagebox.showerror("Feed unavailable",
                             f"{message}\n\nThe cached feed is used when it exists; "
                             "check the connection and try again.")

    def _sorted(self, servers: list[feed.Server]) -> list[feed.Server]:
        if self._sort_column is not None:
            return self._sorted_by_column(servers, self._sort_column, self._sort_desc)
        mode = (self.sort_var.get() or "score").lower()
        if mode == "latency" and any(server.latency_ms is not None for server in servers):
            return select.rank(servers)
        return select.sort_by(servers, "latency" if mode == "latency" else mode)

    def _sorted_by_column(self, servers: list[feed.Server], column: str,
                         descending: bool) -> list[feed.Server]:
        blacklist = Blacklist(self.store, self.settings.blacklist_ttl)
        rows: list[tuple] = []
        unknown: list[feed.Server] = []
        for server in servers:
            key = self._column_key(server, column, blacklist)
            if key is None:
                unknown.append(server)
            else:
                rows.append((key, server))
        rows.sort(key=lambda row: row[0], reverse=descending)
        return [server for _key, server in rows] + unknown

    def _column_key(self, server: feed.Server, column: str,
                    blacklist: Blacklist):
        if column == "endpoint":
            return server.endpoint.lower()
        if column == "cc":
            return (server.country_short or "").lower()
        if column == "country":
            return (server.country_long or "").lower()
        if column == "latency":
            return server.latency_ms
        if column == "ping":
            return server.ping
        if column == "speed":
            return server.speed_mbps
        if column == "sessions":
            return server.sessions
        if column == "score":
            return server.score
        if column == "state":
            return self._state_text(server, blacklist)
        return None

    def _render_servers(self, servers: list[feed.Server]) -> None:
        self._servers = self._sorted(servers)
        tree = self.tree
        tree.delete(*tree.get_children())
        self._iid_map.clear()
        self._row_index.clear()
        blacklist = Blacklist(self.store, self.settings.blacklist_ttl)
        for index, server in enumerate(self._servers, 1):
            iid = f"{index}:{server.ip}:{server.se_port}"
            self._iid_map[iid] = server
            self._row_index[iid] = index
            stripe = "odd" if index % 2 else "even"
            tree.insert("", "end", iid=iid,
                        values=self._row_values(server, index, blacklist),
                        tags=(stripe, *self._row_tags(server, blacklist)))
        self.probe_label_var.set(
            f"{len(self._servers)} node(s) shown" if self._servers
            else "no node matches this filter"
        )
        if self._probing:
            self.probe_label_var.set(
                f"probing {self._probe_done}/{self._probe_total} \u00b7 "
                f"{self._probe_reachable} reachable"
            )

    def _row_tags(self, server: feed.Server, blacklist: Blacklist) -> tuple[str, ...]:
        tags: list[str] = []
        if server.ip in blacklist:
            tags.append("off")
        if server.latency_ms is not None:
            if server.latency_ms < 150:
                tags.append("fast")
            elif server.latency_ms < 300:
                tags.append("mid")
            else:
                tags.append("slow")
        elif server.ip in self._probed:
            tags.append("unreachable")
        return tuple(tags)

    def _state_text(self, server: feed.Server, blacklist: Blacklist) -> str:
        if server.ip in blacklist:
            return "blacklisted"
        if not server.port_known:
            return "no port"
        return ""

    def _row_values(self, server: feed.Server, index: int, blacklist: Blacklist) -> tuple:
        if server.latency_ms is not None:
            latency = f"{server.latency_ms:.0f} ms"
        elif server.ip in self._probed:
            latency = "no answer"
        else:
            latency = "-"
        flag = self._state_text(server, blacklist)
        return (
            index,
            server.endpoint,
            server.country_short or "??",
            server.country_long or "",
            latency,
            "-" if server.ping is None else f"{server.ping} ms",
            f"{server.speed_mbps:.0f} Mbps",
            server.sessions,
            f"{server.score:,}",
            flag,
        )

    def _on_tree_select(self, _event=None) -> None:
        selection = self.tree.selection()
        self._selected = self._iid_map.get(selection[0]) if selection else None

    # -- latency probing -------------------------------------------------
    def on_ping(self) -> None:
        if self._probing:
            self._probe_stop.set()
            self.probe_label_var.set("stopping: in-flight probes finish")
            return
        if not self._servers:
            messagebox.showinfo("No nodes", "Refresh the feed first.")
            return
        pool = list(self._servers)
        settings = self.settings
        self._probing = True
        self._probe_stop.clear()
        self._probed.clear()
        self._probe_done = 0
        self._probe_total = len(pool)
        self._probe_reachable = 0
        self.progress.configure(maximum=len(pool), value=0)
        self.probe_label_var.set(f"probing 0/{len(pool)} ...")
        self._update_buttons()
        self.log.info(f"ui: latency check on {len(pool)} node(s) "
                      f"({settings.probe_workers} workers, best of "
                      f"{settings.probe_attempts})")

        def on_result(server: feed.Server) -> None:
            if not self._probe_stop.is_set():
                self.events.put(("probe_result", server))

        def worker() -> None:
            started = time.time()
            try:
                reachable = probe.probe_servers(
                    pool,
                    timeout=settings.probe_timeout,
                    attempts=settings.probe_attempts,
                    workers=settings.probe_workers,
                    on_result=on_result,
                )
                self.events.put(("probe_done", {
                    "reachable": len(reachable),
                    "total": len(pool),
                    "seconds": time.time() - started,
                    "stopped": self._probe_stop.is_set(),
                }))
            except Exception as exc:
                self.events.put(("probe_error", f"{type(exc).__name__}: {exc}"))

        self._probe_thread = threading.Thread(target=worker, daemon=True,
                                              name="vpngate-probe")
        self._probe_thread.start()

    def _on_latency(self, payload) -> None:
        ip, milliseconds = payload
        if milliseconds is not None:
            self._latency_by_ip[str(ip)] = float(milliseconds)

    def _on_probe_result(self, server: feed.Server) -> None:
        self._probe_done += 1
        self._probed.add(server.ip)
        if server.latency_ms is not None:
            self._probe_reachable += 1
            self._latency_by_ip[server.ip] = server.latency_ms
        self.progress.configure(value=self._probe_done)
        self.probe_label_var.set(
            f"probing {self._probe_done}/{self._probe_total} \u00b7 "
            f"{self._probe_reachable} reachable"
        )
        for iid, candidate in self._iid_map.items():
            if candidate is server:
                blacklist = Blacklist(self.store, self.settings.blacklist_ttl)
                stripe = "odd" if self._row_index[iid] % 2 else "even"
                self.tree.item(iid, values=self._row_values(server,
                                                            self._row_index[iid],
                                                            blacklist),
                               tags=(stripe, *self._row_tags(server, blacklist)))
                break

    def _on_probe_done(self, info: dict) -> None:
        self._probing = False
        self.progress.configure(value=self.progress.cget("maximum"))
        if info.get("stopped"):
            self.probe_label_var.set(f"stopped after {self._probe_done} probe(s)")
            self.log.info(f"ui: latency check stopped after {self._probe_done} probe(s)")
        else:
            self.probe_label_var.set(
                f"{info['reachable']}/{info['total']} reachable in "
                f"{info['seconds']:.1f}s"
            )
            self.log.info(
                f"ui: latency check done: {info['reachable']}/{info['total']} "
                f"reachable in {info['seconds']:.1f}s"
            )
        if self._sort_column in ("latency", "ping") or \
                (self._sort_column is None
                 and (self.sort_var.get() or "").lower() == "latency"):
            self._render_servers(self._servers)
        self._update_buttons()

    def _on_probe_error(self, message: str) -> None:
        self._probing = False
        self.probe_label_var.set("latency check failed")
        self.log.error(f"ui: latency check failed: {message}")
        self._update_buttons()
        messagebox.showerror("Latency check failed", message)

    # -- connect / disconnect --------------------------------------------
    def on_connect(self) -> None:
        if self._connecting:
            return
        if self.watch_var.get():
            self._start_watch()
        else:
            self._start_connect()

    def on_connect_selected(self) -> None:
        if self._connecting:
            return
        if self._selected is None:
            messagebox.showinfo("Pick a node",
                                "Select a row in the Servers tab first.")
            return
        self._start_connect(self._selected)

    def _countries_for_connect(self) -> list[str]:
        chosen = self._country_filter()
        return chosen or list(self.settings.preferred_countries)

    def _start_connect(self, server: feed.Server | None = None) -> None:
        settings = self.settings
        countries = self._countries_for_connect()
        self._connecting = True
        self._update_buttons()
        self._kick_status()
        target_label = server.label() if server else ", ".join(countries) or "any country"
        self.status_var.set(f"connecting to {target_label} ...")
        self.log.info(f"ui: connect ({target_label})")

        def worker() -> None:
            lock = state.InstanceLock(self.store)
            if not lock.acquire("connect"):
                holder = lock.holder() or {}
                self.events.put(("connect_result", {
                    "ok": False,
                    "error": f"another vpngate process owns the tunnel "
                             f"(pid {holder.get('pid')}, {holder.get('purpose')})",
                }))
                self.events.put(("busy", False))
                return
            try:
                baseline = _session_baseline(settings, self.store)
                driver = SoftEtherDriver(settings, log=self.log)
                if server is not None:
                    targets = [server]
                else:
                    discovery = feed.discover(settings, force=False, store=self.store,
                                              log=self.log)
                    servers = select.filter_servers(
                        discovery.servers,
                        countries=countries,
                        exclude=settings.exclude_countries,
                        min_speed_mbps=settings.min_speed_mbps,
                        max_sessions=settings.max_sessions,
                        blacklist=Blacklist(self.store, settings.blacklist_ttl),
                    )
                    if not servers:
                        self.events.put(("connect_result", {
                            "ok": False,
                            "error": f"no candidate node for "
                                     f"{', '.join(countries) or 'any country'}; "
                                     f"try another country or refresh the feed",
                        }))
                        return
                    pool = select.sort_by(servers, "score")[:CONNECT_POOL]
                    self.events.put(("diag_text", (
                        f"probing {len(pool)} of {len(servers)} node(s) for "
                        f"{', '.join(countries) or 'any country'} ...", "muted")))
                    ranked = select.rank(probe.probe_settings(pool, settings))
                    if not ranked:
                        self.events.put(("connect_result", {
                            "ok": False,
                            "error": "no node answered on its SoftEther port",
                        }))
                        return
                    targets = ranked
                blacklist = Blacklist(self.store, settings.blacklist_ttl)
                attempts = max(1, int(settings.connect_attempts))
                for index, candidate in enumerate(targets[:attempts], 1):
                    self.events.put(("diag_text", (
                        f"attempting {candidate.label()} ({index}/"
                        f"{min(len(targets), attempts)}) ...", "muted")))
                    if candidate.latency_ms is None:
                        measured = probe.tcp_latency(
                            candidate.ip, candidate.se_port or 443,
                            timeout=settings.probe_timeout, attempts=1,
                        )
                        if measured is not None:
                            candidate.latency_ms = measured
                            self.events.put(("latency", (candidate.ip, measured)))
                    else:
                        self.events.put(("latency", (candidate.ip, candidate.latency_ms)))
                    try:
                        verification = driver.start(candidate, baseline=baseline)
                    except (TunnelError, VpncmdError) as exc:
                        blacklist.add(candidate.ip, "connect failed")
                        self.log.warn(f"ui: connect {candidate.label()} failed: {exc}")
                        continue
                    _record_session(self.store, settings, candidate, verification)
                    if settings.block_ipv6:
                        self._apply_ipv6_block(settings)
                    self.events.put(("connect_result", {
                        "ok": True, "server": candidate,
                        "verification": verification,
                    }))
                    return
                self.events.put(("connect_result", {
                    "ok": False,
                    "error": "all attempts failed; the nodes are blacklisted for "
                             f"{settings.blacklist_ttl // 60} min",
                }))
            except Exception as exc:
                self.events.put(("connect_result", {
                    "ok": False, "error": f"{type(exc).__name__}: {exc}",
                }))
            finally:
                lock.release()

        self._connect_thread = threading.Thread(target=worker, daemon=True,
                                                name="vpngate-connect")
        self._connect_thread.start()

    def _start_watch(self) -> None:
        settings = self.settings
        countries = self._countries_for_connect()
        self._connecting = True
        self._update_buttons()
        self._kick_status()
        self.status_var.set("starting the watchdog ...")
        self.log.info(f"ui: stay connected ({', '.join(countries) or 'any country'})")

        def candidates(refresh: bool) -> list[feed.Server]:
            discovery = feed.discover(settings, force=refresh, store=self.store,
                                      log=self.log)
            servers = select.filter_servers(
                discovery.servers,
                countries=countries,
                exclude=settings.exclude_countries,
                min_speed_mbps=settings.min_speed_mbps,
                max_sessions=settings.max_sessions,
                blacklist=Blacklist(self.store, settings.blacklist_ttl),
            )
            if not servers:
                return []
            pool = select.sort_by(servers, "score")[:CONNECT_POOL]
            ranked = select.rank(probe.probe_settings(pool, settings))
            for probed in ranked:
                self.events.put(("latency", (probed.ip, probed.latency_ms)))
            return ranked

        def worker() -> None:
            lock = state.InstanceLock(self.store)
            if not lock.acquire("watch"):
                holder = lock.holder() or {}
                self.events.put(("connect_result", {
                    "ok": False,
                    "error": f"another vpngate process owns the tunnel "
                             f"(pid {holder.get('pid')}, {holder.get('purpose')})",
                }))
                return
            reason = ""
            supervisor = session.Supervisor(settings, self.store, self.log,
                                            candidates=candidates)
            if settings.block_ipv6:
                supervisor.on_connected = lambda _srv, _ver: self._apply_ipv6_block(settings)
            self._supervisor = supervisor
            try:
                with contextlib.redirect_stdout(_NullWriter()):
                    outcome = supervisor.run()
                reason = outcome.reason
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                self.log.error(f"ui: watchdog stopped: {reason}")
            finally:
                self._supervisor = None
                lock.release()
                self.events.put(("watch_stopped", reason))

        self._watch_thread = threading.Thread(target=worker, daemon=True,
                                              name="vpngate-watch")
        self._watch_thread.start()

    def _apply_ipv6_block(self, settings: config.Settings) -> None:
        """Keep IPv6 inside the tunnel; one UAC prompt at most."""
        ok, detail = guard.contain(self.log)
        if ok:
            self.log.info(f"ipv6: {detail}")
        else:
            self.log.warn(f"ipv6: {detail}")
        self.events.put(("diag_text", (detail, "ok" if ok else "fail")))

    def on_disconnect(self) -> None:
        if self._disconnect_thread and self._disconnect_thread.is_alive():
            return
        settings = self.settings
        self.status_var.set("disconnecting ...")
        self.log.info("ui: disconnect")
        supervisor = self._supervisor

        def worker() -> None:
            if supervisor is not None:
                supervisor.request_stop()
                if self._watch_thread is not None:
                    self._watch_thread.join(timeout=20)
            try:
                report = SoftEtherDriver(settings, log=self.log).stop()
                restored_v6, v6_detail = guard.release(self.log)
                if v6_detail:
                    self.log.info(f"ipv6: {v6_detail}")
                record = state.load_session(self.store) or {}
                blocked = list(record.get("ipv6_blocked") or [])
                if blocked:
                    try:
                        restored, errors = leaks.unblock_ipv6(blocked)
                    except leaks.LeakError as exc:
                        restored, errors = [], [str(exc)]
                    if restored:
                        self.log.info(f"ipv6: re-enabled on {', '.join(restored)}")
                    for error in errors:
                        self.log.warn(f"ipv6 still disabled: {error}")
                state.clear_session(self.store)
                self.events.put(("disconnect_done", report))
            except Exception as exc:
                self.events.put(("alert", (
                    "Could not disconnect",
                    f"{type(exc).__name__}: {exc}",
                )))

        self._disconnect_thread = threading.Thread(target=worker, daemon=True,
                                                   name="vpngate-disconnect")
        self._disconnect_thread.start()

    def _on_connect_result(self, info: dict) -> None:
        self._connecting = False
        self._update_buttons()
        self._kick_status()
        if info.get("ok"):
            server = info.get("server")
            verification = info.get("verification")
            self.status_var.set(f"connected to {server.label() if server else '?'}")
            self.log.info(
                f"ui: connected {server.label() if server else '?'} "
                f"\u00b7 {verification.summary() if verification else ''}"
            )
        else:
            error = info.get("error") or "connect failed"
            self.status_var.set("connection failed")
            self.log.error(f"ui: {error}")
            messagebox.showerror("Could not connect", error)

    def _on_watch_stopped(self, reason: str) -> None:
        self._connecting = False
        self._update_buttons()
        self._kick_status()
        if reason == "interrupted":
            self.status_var.set("watchdog stopped \u00b7 the tunnel stays connected")
            self.log.info("ui: watchdog stopped; the tunnel stays connected")
        elif reason:
            self.status_var.set(f"watchdog stopped: {reason}")
            self.log.error(f"ui: watchdog stopped: {reason}")

    def _on_disconnect_done(self, report: str) -> None:
        self._update_buttons()
        self._kick_status()
        self.status_var.set("disconnected" + (f" \u00b7 {report}" if report else ""))
        self.log.info("ui: disconnected" + (f" \u00b7 {report}" if report else ""))
        if report and "no IPv4 default route" in report:
            messagebox.showwarning(
                "Default route missing",
                "No IPv4 default route on a physical adapter. Reconnect the network "
                "or run `ipconfig /renew`.",
            )

    def _watch_alive(self) -> bool:
        return bool(self._watch_thread and self._watch_thread.is_alive())

    def _update_buttons(self) -> None:
        busy = self._connecting
        self.btn_connect.configure(state="disabled" if busy else "normal")
        self.btn_refresh.configure(state="disabled" if busy else "normal")
        self.btn_connect_selected.configure(state="disabled" if busy else "normal")
        self.btn_ping.configure(state="disabled" if busy else "normal",
                                text="Stop" if self._probing else "Ping all nodes")

    # -- settings --------------------------------------------------------
    def _fill_settings(self) -> None:
        for field, (var, kind) in self.setting_widgets.items():
            value = getattr(self.settings, field)
            if kind == "bool":
                var.set(bool(value))
            elif kind == "list":
                var.set(", ".join(value or []))
            else:
                var.set("" if value is None else str(value))

    def _parse_settings(self) -> dict:
        values: dict = {}
        for _section, items in SETTING_SECTIONS:
            for field, label, kind, _help in items:
                var, _kind = self.setting_widgets[field]
                raw = var.get()
                if kind == "bool":
                    values[field] = bool(raw)
                elif kind == "list":
                    text = str(raw).replace(";", ",")
                    values[field] = [part.strip() for part in text.split(",")
                                     if part.strip()]
                elif kind in ("int", "float"):
                    text = str(raw).strip()
                    caster = int if kind == "int" else float
                    try:
                        values[field] = caster(text)
                    except ValueError:
                        raise ValueError(f"{label}: '{text}' is not a "
                                         f"{'whole number' if kind == 'int' else 'number'}")
                else:
                    text = str(raw).strip()
                    values[field] = text or (None if field == "vpncmd_path" else text)
        return values

    def save_settings(self) -> None:
        try:
            values = self._parse_settings()
        except ValueError as exc:
            messagebox.showerror("Invalid setting", str(exc))
            return
        for field, value in values.items():
            setattr(self.settings, field, value)
        try:
            path = self.settings.save()
        except OSError as exc:
            messagebox.showerror("Could not save", str(exc))
            return
        self.log.info(f"ui: settings saved to {path}")
        self.status_var.set(f"settings saved \u00b7 {path}")
        messagebox.showinfo("Settings saved",
                            f"{len(values)} setting(s) written to\n{path}\n\n"
                            "They apply to the next connect, probe or feed refresh.")

    def reload_settings(self) -> None:
        self.settings = config.load()
        self._fill_settings()
        self.log.info("ui: settings reloaded from disk")
        self.status_var.set("settings reloaded")

    def default_settings(self) -> None:
        if not messagebox.askyesno("Restore defaults",
                                   "Reset every field to the built-in default? "
                                   "Nothing is written until you press Save."):
            return
        self.settings = config.Settings()
        self._fill_settings()
        self.status_var.set("defaults loaded \u00b7 press Save settings to write them")

    # -- diagnostics -----------------------------------------------------
    def _diag_write(self, text: str, tag: str | None = None) -> None:
        widget = self.diag_text
        widget.configure(state="normal")
        widget.insert("end", text + "\n", tag or ())
        widget.see("end")
        widget.configure(state="disabled")

    def _on_diag_text(self, payload) -> None:
        text, tag = payload
        self._diag_write(text, tag)

    def _on_alert(self, payload) -> None:
        title, message = payload
        messagebox.showerror(title, message)

    def run_doctor(self) -> None:
        settings = self.settings
        self.diag_text.configure(state="normal")
        self.diag_text.delete("1.0", "end")
        self.diag_text.configure(state="disabled")
        self._diag_write("running preflight checks (read-only) ...", "muted")
        self.status_var.set("running doctor ...")

        def worker() -> None:
            try:
                checks = doctor(settings)
            except Exception as exc:
                self.events.put(("diag_text", (f"doctor failed: {exc}", "fail")))
                return
            self.events.put(("doctor", checks))

        threading.Thread(target=worker, daemon=True, name="vpngate-doctor").start()

    def _on_doctor(self, checks) -> None:
        self.diag_text.configure(state="normal")
        self.diag_text.delete("1.0", "end")
        self.diag_text.configure(state="disabled")
        self._diag_write(f"doctor  v{__version__}  "
                         f"python {sys.version.split()[0]}  "
                         f"admin {'yes' if netutil.is_admin() else 'no'}\n", "title")
        failed = 0
        for check in checks:
            if check.ok:
                tag, mark = "ok", "[ OK ]"
            elif check.fatal:
                tag, mark = "fail", "[FAIL]"
                failed += 1
            else:
                tag, mark = "warn", "[WARN]"
            self._diag_write(f"{mark} {check.name}", tag)
            self._diag_write(f"        {check.detail}", "muted")
        self._diag_write("")
        if failed:
            self._diag_write(f"{failed} blocking check(s) failed: fix those before connecting.", "fail")
            self.status_var.set(f"doctor: {failed} blocking check(s) failed")
        else:
            self._diag_write("preflight clean.", "ok")
            self.status_var.set("doctor: preflight clean")

    def run_leak(self) -> None:
        settings = self.settings
        self._diag_write("\nrunning the DNS + IPv6 leak check ...", "muted")
        self.status_var.set("running the leak check ...")

        def worker() -> None:
            try:
                report = leaks.check(settings, log=self.log)
            except Exception as exc:
                self.events.put(("diag_text", (f"leak check failed: {exc}", "fail")))
                return
            self.events.put(("leak", report))

        threading.Thread(target=worker, daemon=True, name="vpngate-leak").start()

    def _on_leak(self, report: leaks.LeakReport) -> None:
        self._diag_write("")
        self._diag_write("leak check", "title")
        if not report.connected:
            self._diag_write("not connected: connect first, then check for leaks.", "warn")
            self.status_var.set("leak check: not connected")
            return
        self._diag_write(
            f"adapter {report.adapter_ip} on '{report.nic_name}', default route via "
            f"'{report.default_route}'", "muted"
        )
        if netutil.alias_matches(report.default_route or "", report.nic_name):
            self._diag_write("DNS  [ OK ] default route is the tunnel", "ok")
        else:
            self._diag_write("DNS  [WARN] default route is NOT the tunnel", "warn")
        if report.dns_leak:
            self._diag_write("     [LEAK] no resolver pushed: the ISP resolver is in use",
                             "fail")
        else:
            self._diag_write(f"     tunnel resolvers: {', '.join(report.vpn_dns)}", "muted")
        for answer in report.dns_answers:
            if answer.answered:
                extra = f", {len(answer.ips)} A record(s)" if answer.ips else ""
                self._diag_write(
                    f"     {answer.server} answered in {answer.ms:.0f} ms on "
                    f"'{answer.adapter}'{extra}", "muted")
            else:
                self._diag_write(f"     {answer.server} silent on '{answer.adapter}'",
                                 "muted")
        if report.ipv6_leak:
            self._diag_write(
                f"IPv6 [LEAK] egress {report.ipv6_egress} via "
                f"{report.ipv6_egress_url}: bypasses the tunnel", "fail")
            for alias, address in report.ipv6_global:
                self._diag_write(f"     '{alias}' holds {address}", "muted")
            self._diag_write("     fix: Block IPv6 (needs Administrator), or the "
                             "block_ipv6 setting before connecting", "muted")
        else:
            self._diag_write("IPv6 [ OK ] no IPv6 egress while the tunnel is up", "ok")
        verdict = "no leaks" if report.ok else "LEAKS FOUND"
        self._diag_write(verdict, "ok" if report.ok else "fail")
        self.status_var.set(f"leak check: {verdict}")

    def on_block_ipv6(self) -> None:
        settings = self.settings
        self.status_var.set("disabling IPv6 on physical adapters ...")

        def worker() -> None:
            ok, detail = guard.contain(self.log)
            self.events.put(("diag_text", (
                detail + "  (disconnect restores IPv6)" if ok else detail,
                "ok" if ok else "fail")))

        threading.Thread(target=worker, daemon=True, name="vpngate-block6").start()

    def on_unblock_ipv6(self) -> None:
        def worker() -> None:
            ok, detail = guard.release(self.log)
            self.events.put(("diag_text", (
                detail or "IPv6 was not blocked: nothing to restore",
                "ok" if ok else "fail")))
            record = state.load_session(self.store) or {}
            aliases = list(record.get("ipv6_blocked") or [])
            if not aliases:
                return
            try:
                restored, errors = leaks.unblock_ipv6(aliases)
            except leaks.LeakError as exc:
                self.events.put(("diag_text", (f"IPv6 not restored: {exc}", "fail")))
                return
            if restored:
                record["ipv6_blocked"] = [alias for alias in aliases
                                          if alias not in restored]
                state.save_session(self.store, record)
                self.events.put(("diag_text", (
                    f"IPv6 re-enabled on {', '.join(restored)}", "ok")))
            for error in errors:
                self.events.put(("diag_text", (f"IPv6 still disabled: {error}", "fail")))

        self.status_var.set("re-enabling IPv6 ...")
        threading.Thread(target=worker, daemon=True, name="vpngate-unblock6").start()

    # -- shutdown --------------------------------------------------------
    def on_close(self) -> None:
        if self._watch_alive():
            if not messagebox.askyesno(
                "Stop staying connected?",
                "Closing the window stops the watchdog. The tunnel itself stays "
                "connected (the SoftEther service owns it) until you press "
                "Disconnect or run `vpngate disconnect`.",
            ):
                return
            if self._supervisor is not None:
                self._supervisor.request_stop()
        self._closing = True
        self._stop.set()
        self._status_kick.set()
        self.log.info("ui: window closed")
        try:
            self.root.destroy()
        except tk.TclError:
            pass


# -- entry point -----------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Open the window and block until it is closed."""
    term.configure("never")  # the CLI's ANSI helpers must never leak into widgets
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"cannot open a window: {exc}", file=sys.stderr)
        return 1
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
