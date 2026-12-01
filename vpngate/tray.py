"""Native Windows tray icon, quick-settings menu and status toasts (ctypes).

A VPN client belongs in the notification area, not in a taskbar window, so this
module talks to the shell directly: ``Shell_NotifyIcon`` for the icon, a real
``CreatePopupMenu`` window for the right-click menu and ``NIF_INFO`` balloons for
state changes (Windows 10/11 surface those as Action Center toasts).

Everything is stdlib ``ctypes``: the menu is an actual Win32 menu, so it picks up
the system theme, keyboard navigation, checkmarks and the bold default item for
free - it looks like part of Windows because it *is* part of Windows.

The message loop runs on its own thread. Menu items are rebuilt every time the
menu opens (``menu()`` callback), so what it shows always matches the live
state; commands are dispatched on that same thread.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import threading

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 1

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x0001
NIF_ICON = 0x0002
NIF_TIP = 0x0004
NIF_INFO = 0x0010
NIIF_NONE = 0x0000
NIIF_INFO = 0x0001
NIIF_WARNING = 0x0002
NIIF_ERROR = 0x0003
NIIF_NOSOUND = 0x0010

MF_STRING = 0x0000
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_UNCHECKED = 0x0000
MF_DEFAULT = 0x1000

TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

ID_FIRST = 1000


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    """NOTIFYICONDATAW v3, the layout Windows 10/11 expects on x64."""

    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wt.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
)

# Explicit prototypes: ctypes cannot infer a unicode string argument, and a
# silently mis-typed HWND would corrupt every call that follows.
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = wt.WORD
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wt.HWND
user32.CreatePopupMenu.restype = wt.HANDLE
user32.AppendMenuW.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.AppendMenuW.restype = wt.BOOL
user32.TrackPopupMenu.argtypes = [
    wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p,
]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.LoadImageW.argtypes = [
    wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT,
]
user32.LoadImageW.restype = wt.HANDLE
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.DestroyMenu.argtypes = [wt.HANDLE]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL


def item(label: str, action=None, *, checked: bool | None = None,
         enabled: bool = True, default: bool = False, items=None) -> dict:
    """One menu entry. ``items`` turns it into a submenu; no action = header."""
    return {
        "label": label,
        "action": action,
        "checked": checked,
        "enabled": enabled,
        "default": default,
        "items": items,
    }


def sep() -> dict:
    return {"separator": True}


class Tray:
    """A tray icon with a state-driven native menu and balloon notifications."""

    CLASS_NAME = "VPnGateTrayWindow"
    TIP_LIMIT = 120

    def __init__(
        self,
        *,
        title: str,
        icon: str,
        icon_active: str | None = None,
        menu,
        on_left_click=None,
        tooltip: str = "",
    ) -> None:
        self.title = title
        self.icon_path = icon
        self.icon_active_path = icon_active or icon
        self.menu = menu
        self.on_left_click = on_left_click
        self.tooltip = tooltip or title

        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._wndproc = WNDPROC(self._on_message)
        self._commands: dict[int, object] = {}
        self._icons: dict[str, int] = {}
        self._state = "idle"
        self._lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------
    def start(self, timeout: float = 10.0) -> bool:
        """Create the icon on its own thread; True once the shell accepted it."""
        if self._hwnd:
            return True
        self._thread = threading.Thread(
            target=self._run, name="vpngate-tray", daemon=True
        )
        self._thread.start()
        return self._ready.wait(timeout) and self._hwnd is not None

    def stop(self) -> None:
        self._stop.set()
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def set_state(self, state: str, tooltip: str | None = None) -> None:
        """``idle`` or ``active``: swaps the icon colour and the tooltip."""
        with self._lock:
            self._state = state
            if tooltip:
                self.tooltip = tooltip[: self.TIP_LIMIT]
        self._refresh_icon()

    def notify(self, title: str, message: str, kind: str = "info") -> None:
        """Show a status toast through the shell (Action Center keeps it)."""
        if not self._hwnd:
            return
        data = self._data()
        data.uFlags = NIF_INFO | NIF_ICON | NIF_MESSAGE | NIF_TIP
        data.szInfo = message[: 255]
        data.szInfoTitle = title[:63]
        data.uVersion = 4000
        data.dwInfoFlags = {
            "warning": NIIF_WARNING,
            "error": NIIF_ERROR,
            "none": NIIF_NONE,
        }.get(kind, NIIF_INFO)
        data.hIcon = self._icon()
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    # -- internals -------------------------------------------------------
    def _icon(self) -> int:
        path = self.icon_active_path if self._state == "active" else self.icon_path
        if path not in self._icons:
            handle = user32.LoadImageW(
                None, path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            self._icons[path] = handle or 0
        return self._icons[path]

    def _data(self) -> NOTIFYICONDATAW:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAYICON
        data.hIcon = self._icon()
        data.szTip = self.tooltip
        return data

    def _refresh_icon(self) -> None:
        if not self._hwnd:
            return
        data = self._data()
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    def _run(self) -> None:
        instance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = instance
        wc.lpszClassName = self.CLASS_NAME
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            return
        self._hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, self.title, 0, 0, 0, 0, 0, None, None, instance, None
        ) or 0
        if not self._hwnd:
            self._ready.set()
            return
        data = self._data()
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data))
        self._ready.set()

        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        try:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data()))
        finally:
            self._hwnd = None

    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            event = int(lparam) & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._click()
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._popup(hwnd)
            return 0
        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        if msg == WM_COMMAND:
            self._dispatch(int(wparam) & 0xFFFF)
            return 0
        if msg == self._taskbar_created:
            # Explorer restarted: the shell forgot our icon, so add it again.
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data()))
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    _taskbar_created = 0

    def _click(self) -> None:
        if self.on_left_click is not None:
            try:
                self.on_left_click()
            except Exception:  # a UI fault must not kill the tray thread
                pass

    def _build(self, entries, menu=None, top=True):
        """Append ``entries`` to a Win32 menu; returns the menu handle."""
        if menu is None:
            menu = user32.CreatePopupMenu()
        if top:
            self._commands = {}
        for entry in entries or []:
            if not entry:
                continue
            if entry.get("separator"):
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                continue
            flags = MF_STRING
            if not entry.get("enabled", True) or not (entry.get("action") or entry.get("items")):
                flags |= MF_GRAYED
            if entry.get("checked") is True:
                flags |= MF_CHECKED
            elif entry.get("checked") is False:
                flags |= MF_UNCHECKED
            if entry.get("default"):
                flags |= MF_DEFAULT
            label = entry.get("label", "")
            if entry.get("items") is not None:
                flags |= MF_POPUP
                submenu = self._build(entry["items"], None, top=False)
                user32.AppendMenuW(menu, flags, int(submenu), label)
                continue
            command = 0
            action = entry.get("action")
            if action is not None:
                command = ID_FIRST + len(self._commands)
                self._commands[command] = action
            user32.AppendMenuW(menu, flags, command, label)
        return menu

    def _popup(self, hwnd) -> None:
        try:
            entries = self.menu()
        except Exception:
            return
        menu = self._build(entries)
        point = wt.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # Required Win32 dance: foreground first, and post a null message after,
        # otherwise the menu stays stuck on screen when the user clicks away.
        user32.SetForegroundWindow(hwnd)
        command = user32.TrackPopupMenu(
            menu,
            TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD,
            point.x,
            point.y,
            0,
            hwnd,
            None,
        )
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if command:
            self._dispatch(command)

    def _dispatch(self, command: int) -> None:
        action = self._commands.get(command)
        if action is None:
            return
        try:
            action()
        except Exception:
            pass


Tray._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")


def available() -> bool:
    """The tray needs a Windows shell; everything else stays usable without it."""
    return os.name == "nt"
