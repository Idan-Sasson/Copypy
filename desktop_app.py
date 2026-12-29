"""
Copypy Desktop App for Windows.
Launches the Copypy LAN HTTPS server (for iPad PWA & Shortcuts) in the background
and opens a native tray-locked compact popup directly above Copypy's tray icon
(with a Pop-Out button for a movable standalone window), Per-Monitor DPI v2 scaling,
exact LTR/RTL (Hebrew) taskbar support, and a native WinForms System Tray icon.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
from ctypes import wintypes
import faulthandler
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

# Enable Per-Monitor DPI Awareness V2 BEFORE importing webview/WinForms so the
# window and WebView2 stay razor-sharp when dragged between monitors with different scaling.
if sys.platform == "win32":
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            # Fallback: PROCESS_PER_MONITOR_DPI_AWARE = 2
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

import uvicorn
import webview

import app as copypy_app
from certs import CERTS_DIR, ensure_certificates, get_local_ips
from clipboard_watcher import (
    IS_WINDOWS,
    RECEIVED_FILES_DIR,
    save_received_file_safe,
    write_windows_clipboard_file_path,
    write_windows_clipboard_image,
    write_windows_clipboard_image_file,
    write_windows_clipboard_text,
)
from remote_client import RemoteHubBridge, load_client_config, save_client_config
from tunnel import ensure_tailscale_funnel, get_tailscale_status

BASE_DIR = Path(__file__).parent
ICON_PATH = BASE_DIR / "static" / "icons" / "icon-192.png"
LOG_PATH = CERTS_DIR / "desktop_app.log"
DEFAULT_LOCAL_PORT = 8787
TRAY_POPUP_WIDTH = 348
TRAY_POPUP_HEIGHT = 532
HOVER_DWELL_SECONDS = 0.50
SPI_GETWORKAREA = 0x0030
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("guidItem", _GUID),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


if IS_WINDOWS:
    # Use private WinDLL instances so setting argtypes/restype NEVER mutates the global
    # ctypes.windll.user32 singleton (which pywebview relies on with untyped None args!).
    _shell32 = ctypes.WinDLL("shell32")
    _shell32.Shell_NotifyIconGetRect.argtypes = [
        ctypes.POINTER(_NOTIFYICONIDENTIFIER),
        ctypes.POINTER(wintypes.RECT),
    ]
    _shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long

    _user32 = ctypes.WinDLL("user32")
    _user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    _user32.MonitorFromPoint.restype = wintypes.HMONITOR
    _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(wintypes.POINT),
        ctypes.POINTER(_SIZE),
        wintypes.HDC,
        ctypes.POINTER(wintypes.POINT),
        wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION),
        wintypes.DWORD,
    ]
    _user32.UpdateLayeredWindow.restype = wintypes.BOOL

    _gdi32 = ctypes.WinDLL("gdi32")
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL


def _hide_window_from_taskbar(target_window: webview.Window) -> None:
    """
    Apply WS_EX_TOOLWINDOW (and clear WS_EX_APPWINDOW) on the tray popup HWND so Windows
    never shows a taskbar icon for it — keeping the HWND intact so WebView2 stays alive.
    """
    if not IS_WINDOWS:
        return
    try:
        from System import Action  # type: ignore

        form = getattr(target_window, "native", None)
        if form is None:
            return

        def _apply() -> None:
            hwnd = int(form.Handle.ToInt64())
            was_visible = bool(_user32.IsWindowVisible(hwnd))
            ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new_ex = (ex & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW
            if was_visible:
                _user32.ShowWindow(hwnd, SW_HIDE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_ex)
            if was_visible:
                _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

        if form.InvokeRequired:
            form.Invoke(Action(_apply))
        else:
            _apply()
    except Exception:
        _log(traceback.format_exc())


def _set_window_copypy_icon(target_window: webview.Window) -> None:
    """Set Copypy's blue clipboard icon on the movable standalone window instead of Python's default icon."""
    if not IS_WINDOWS or not ICON_PATH.exists():
        return
    try:
        from System import Action  # type: ignore
        from System.Drawing import Bitmap, Icon  # type: ignore

        form = getattr(target_window, "native", None)
        if form is None:
            return

        def _apply() -> None:
            bmp = Bitmap(str(ICON_PATH))
            form.Icon = Icon.FromHandle(bmp.GetHicon())

        if form.InvokeRequired:
            form.Invoke(Action(_apply))
        else:
            _apply()
    except Exception:
        _log(traceback.format_exc())


def _startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Copypy.lnk"


def _is_startup_enabled() -> bool:
    return IS_WINDOWS and _startup_shortcut_path().exists()


def _set_startup_enabled(enable: bool) -> bool:
    """Create or remove Copypy.lnk in the Windows user Startup folder."""
    if not IS_WINDOWS:
        return False
    lnk = _startup_shortcut_path()
    if not enable:
        try:
            lnk.unlink(missing_ok=True)
        except Exception:
            _log(traceback.format_exc())
        return False

    try:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.exists():
            pythonw = Path(sys.executable)
        script = (BASE_DIR / "desktop_app.py").resolve()
        lnk.parent.mkdir(parents=True, exist_ok=True)

        # Create .lnk via Windows Script Host Shell COM object (no extra dependencies)
        import subprocess

        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$s = $ws.CreateShortcut('{str(lnk)}'); "
            f"$s.TargetPath = '{str(pythonw)}'; "
            f"$s.Arguments = '\"{str(script)}\" --minimized'; "
            f"$s.WorkingDirectory = '{str(BASE_DIR.resolve())}'; "
            "$s.Description = 'Copypy PC <-> iPad Clipboard Sync'; "
            "$s.Save()"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            check=True,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        return lnk.exists()
    except Exception:
        _log(traceback.format_exc())
        return False


def _log(msg: str) -> None:
    try:
        CERTS_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


_FAULT_LOG_HANDLE = None


def _install_crash_handlers() -> None:
    """Log any uncaught Python, thread, or native crash to certs/desktop_app.log."""
    global _FAULT_LOG_HANDLE
    try:
        CERTS_DIR.mkdir(parents=True, exist_ok=True)
        _FAULT_LOG_HANDLE = LOG_PATH.open("a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
    except Exception:
        pass

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        _log("UNCAUGHT EXCEPTION:\n" + "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))

    def _thread_excepthook(args) -> None:
        _log(
            f"UNCAUGHT THREAD EXCEPTION ({args.thread}):\n"
            + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook


def _safe_filename(name: str, fallback: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    return clean or fallback


def _extract_clip_bytes(item: Dict[str, Any]) -> Tuple[bytes, str]:
    """Decode a clip item from state.history (inline, local disk, or remote hub) into (raw_bytes, default_filename)."""
    kind = item.get("kind", "text")
    content = item.get("content", "")
    cid = str(item.get("id", "clip"))

    if kind == "text":
        fname = _safe_filename(item.get("filename") or f"copypy-{cid}.txt", f"copypy-{cid}.txt")
        return (content.encode("utf-8"), fname)

    if kind == "pdf":
        fname = _safe_filename(item.get("filename") or f"copypy-{cid}.pdf", f"copypy-{cid}.pdf")
        if not fname.lower().endswith(".pdf"):
            fname += ".pdf"
    elif kind == "image":
        fname = _safe_filename(item.get("filename") or f"copypy-{cid}.png", f"copypy-{cid}.png")
        if not any(fname.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")):
            fname += ".png"
    else:
        fname = _safe_filename(item.get("filename") or f"copypy-{cid}.bin", f"copypy-{cid}.bin")

    # Disk-backed large file: read from local uploads dir or download from remote homeserver hub
    if item.get("stored_on_disk") or not content:
        disk_file = copypy_app._clip_disk_path(cid)
        if disk_file.is_file():
            return (disk_file.read_bytes(), fname)
        if copypy_app.state.remote_hub_url:
            import urllib.request

            url = f"{copypy_app.state.remote_hub_url}/api/clip/{cid}?{urlencode({'pin': copypy_app.state.pin})}"
            with urllib.request.urlopen(url, timeout=120) as resp:
                return (resp.read(), fname)
        raise FileNotFoundError("Clip file is no longer available")

    b64_part = content.split(",", 1)[1] if "," in content else content
    raw = base64.b64decode(b64_part)
    return (raw, fname)


def _get_cursor_pos() -> Optional[Tuple[int, int]]:
    if not IS_WINDOWS:
        return None
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (pt.x, pt.y)
    return None


def _get_monitor_bounds(phys_x: int, phys_y: int) -> Tuple[int, int, int, int]:
    """Return full physical bounds (left, top, right, bottom) of the monitor containing (phys_x, phys_y)."""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1200)
    hmon = _user32.MonitorFromPoint(wintypes.POINT(phys_x, phys_y), MONITOR_DEFAULTTONEAREST)
    if hmon:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            return (r.left, r.top, r.right, r.bottom)
    return (0, 0, 1920, 1200)


def _fix_rtl_shell_icon_rect(
    rect: wintypes.RECT,
    observed_center: Optional[Tuple[int, int]] = None,
) -> wintypes.RECT:
    """
    Work around a Windows 11 RTL (Hebrew/Arabic) taskbar bug where Shell_NotifyIconGetRect
    returns un-mirrored LTR x-coordinates on the right side of the monitor even though
    the tray icon is visually drawn mirrored on the left side.
    """
    if not _is_rtl_windows():
        return rect

    cx = (rect.left + rect.right) // 2
    cy = (rect.top + rect.bottom) // 2
    m_left, _, m_right, _ = _get_monitor_bounds(cx, cy)

    mirrored = wintypes.RECT(
        m_left + (m_right - rect.right),
        rect.top,
        m_left + (m_right - rect.left),
        rect.bottom,
    )
    mcx = (mirrored.left + mirrored.right) // 2

    # If we have a real observed cursor position from MouseMove/MouseClick on the icon,
    # pick whichever (raw vs mirrored) matches reality — or trust the observed cursor directly.
    if observed_center is not None:
        ox, oy = observed_center
        if abs(ox - cx) <= 60 and abs(oy - cy) <= 60:
            return rect
        if abs(ox - mcx) <= 60 and abs(oy - cy) <= 60:
            return mirrored
        half_w = max(18, (rect.right - rect.left) // 2)
        half_h = max(18, (rect.bottom - rect.top) // 2)
        return wintypes.RECT(ox - half_w, oy - half_h, ox + half_w, oy + half_h)

    # Before any mouse calibration: on an RTL taskbar, the tray is on the left half of the monitor,
    # so a rect reported in the right half is Windows 11's un-mirrored LTR coordinate.
    m_mid = (m_left + m_right) / 2.0
    if cx > m_mid:
        return mirrored
    return rect


def _get_tray_icon_rect(
    hwnd: Optional[int],
    uid: Optional[int],
    observed_center: Optional[Tuple[int, int]] = None,
) -> Optional[wintypes.RECT]:
    """Return the exact physical visual screen RECT of Copypy's own tray icon."""
    if not IS_WINDOWS or not hwnd or uid is None:
        return None
    nid = _NOTIFYICONIDENTIFIER()
    nid.cbSize = ctypes.sizeof(_NOTIFYICONIDENTIFIER)
    nid.hWnd = hwnd
    nid.uID = int(uid)
    rect = wintypes.RECT()
    hr = _shell32.Shell_NotifyIconGetRect(ctypes.byref(nid), ctypes.byref(rect))
    if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
        return _fix_rtl_shell_icon_rect(rect, observed_center=observed_center)
    return None


def _get_primary_work_area() -> Tuple[int, int, int, int]:
    """Return primary monitor work area (left, top, right, bottom) in physical pixels."""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1040)
    rect = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return (0, 0, 1920, 1040)


def _get_monitor_work_area_and_scale(phys_x: int, phys_y: int) -> Tuple[Tuple[int, int, int, int], float]:
    """Return (work_area_phys, dpi_scale) for the monitor containing (phys_x, phys_y)."""
    if not IS_WINDOWS:
        return ((0, 0, 1920, 1040), 1.0)
    hmon = _user32.MonitorFromPoint(wintypes.POINT(phys_x, phys_y), MONITOR_DEFAULTTONEAREST)
    work = _get_primary_work_area()
    if hmon:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            work = (r.left, r.top, r.right, r.bottom)
        try:
            dpi_x = wintypes.UINT()
            dpi_y = wintypes.UINT()
            hr = ctypes.windll.shcore.GetDpiForMonitor(
                hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
            )
            if hr == 0 and dpi_x.value > 0:
                return (work, dpi_x.value / 96.0)
        except Exception:
            pass
    return (work, _get_primary_dpi_scale())


def _get_primary_dpi_scale() -> float:
    """Return the primary monitor's DPI scale factor (e.g. 1.0, 1.25, 1.5, 2.0)."""
    if not IS_WINDOWS:
        return 1.0
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi and dpi > 0:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _point_in_rect(x: int, y: int, rect: wintypes.RECT, pad: int = 0) -> bool:
    return (
        (rect.left - pad) <= x <= (rect.right + pad)
        and (rect.top - pad) <= y <= (rect.bottom + pad)
    )


def _get_window_rect(hwnd: int) -> Optional[wintypes.RECT]:
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return rect
    return None


def _is_rtl_windows() -> bool:
    """
    Detect whether Windows UI is Right-to-Left (Hebrew=0x0D, Arabic=0x01, Persian=0x29, Urdu=0x20).
    Checked FIRST because Windows 11's XAML taskbar does not reliably expose TrayNotifyWnd coords.
    """
    if not IS_WINDOWS:
        return False
    try:
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        if (lang_id & 0x3FF) in (0x0D, 0x01, 0x29, 0x20):
            return True
    except Exception:
        pass
    try:
        tray_hwnd = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
        if tray_hwnd:
            exstyle = ctypes.windll.user32.GetWindowLongW(tray_hwnd, -20)
            if exstyle & 0x00400000:  # WS_EX_LAYOUTRTL
                return True
    except Exception:
        pass
    return False


def _compute_popup_phys_pos(
    anchor_phys: Optional[Tuple[int, int]] = None,
    popup_w_phys: Optional[int] = None,
    popup_h_phys: Optional[int] = None,
) -> Tuple[int, int]:
    """
    Compute exact PHYSICAL screen coordinates (x, y) placing the tray popup directly above
    the tray icon anchor (or left/right corner on RTL/LTR Windows if no anchor yet).
    """
    if anchor_phys is not None:
        (w_left, w_top, w_right, w_bottom), scale = _get_monitor_work_area_and_scale(
            anchor_phys[0], anchor_phys[1]
        )
        pw = popup_w_phys if popup_w_phys else int(TRAY_POPUP_WIDTH * scale)
        ph = popup_h_phys if popup_h_phys else int(TRAY_POPUP_HEIGHT * scale)
        margin = max(6, int(8 * scale))
        x = anchor_phys[0] - (pw // 2)
        x = max(w_left + margin, min(x, w_right - pw - margin))
        y = max(w_top + margin, w_bottom - ph - margin)
        return (x, y)

    w_left, w_top, w_right, w_bottom = _get_primary_work_area()
    scale = _get_primary_dpi_scale()
    pw = popup_w_phys if popup_w_phys else int(TRAY_POPUP_WIDTH * scale)
    ph = popup_h_phys if popup_h_phys else int(TRAY_POPUP_HEIGHT * scale)
    margin = max(6, int(10 * scale))
    if _is_rtl_windows():
        x = w_left + margin
    else:
        x = w_right - pw - margin
    y = max(w_top + margin, w_bottom - ph - margin)
    return (x, y)


def _compute_initial_logical_pos() -> Tuple[int, int]:
    """Logical (x, y) for initial pywebview.create_window() before the tray icon HWND exists."""
    phys_x, phys_y = _compute_popup_phys_pos(anchor_phys=None)
    scale = _get_primary_dpi_scale()
    return (int(phys_x / scale), int(phys_y / scale))


def _is_point_in_any_taskbar(x: int, y: int) -> bool:
    if not IS_WINDOWS:
        return False
    user32 = ctypes.windll.user32
    for cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow"):
        hwnd = user32.FindWindowW(cls, None)
        if hwnd and user32.IsWindowVisible(hwnd):
            rect = _get_window_rect(hwnd)
            if rect is not None and _point_in_rect(x, y, rect):
                return True
    return False


class TrayDragMonitor:
    """
    Manages the frameless tray-locked popup window:
    - Clicking Copypy's tray icon opens/closes it directly above the clicked tray icon.
    - Dragging a file from outside the taskbar and hovering specifically over Copypy's
      tray icon for HOVER_DWELL_SECONDS (0.5s) opens the popup directly above the icon,
      and auto-hides it shortly after dropping or releasing outside.
    """

    def __init__(self, tray_window: webview.Window) -> None:
        self.tray_window = tray_window
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._visible = False
        self._opened_by_drag = False
        self._lock = threading.Lock()
        self._hide_after: Optional[float] = None
        self._icon_hwnd: Optional[int] = None
        self._icon_uid: Optional[int] = None
        # Fallback icon center learned directly from NotifyIcon MouseMove / MouseClick
        self._cached_icon_center: Optional[Tuple[int, int]] = None
        # Invisible 40x60 OLE IDropTarget sensor placed over Copypy's tray icon ONLY while dragging
        self._sensor_hwnd: Optional[int] = None
        self._sensor_armed: bool = False
        self._outgoing_drag: bool = False
        self._shown_at: float = 0.0

    def set_outgoing_drag(self, active: bool) -> None:
        with self._lock:
            self._outgoing_drag = active
        if active:
            self.disarm_sensor()

    def set_sensor_hwnd(self, hwnd: Optional[int]) -> None:
        with self._lock:
            self._sensor_hwnd = hwnd

    def _ui_begin_invoke(self, fn) -> bool:
        """Asynchronously dispatch fn onto the WinForms STA UI thread without blocking."""
        try:
            native = getattr(self.tray_window, "native", None)
            if native is not None and not native.IsDisposed:
                from System import Action  # type: ignore

                if native.InvokeRequired:
                    native.BeginInvoke(Action(fn))
                else:
                    fn()
                return True
        except Exception:
            _log(traceback.format_exc())
        return False

    def _arm_sensor(self, icon_rect: wintypes.RECT) -> None:
        with self._lock:
            hwnd = self._sensor_hwnd
            already = self._sensor_armed
            if not hwnd or already or self._visible or self._outgoing_drag:
                return
            self._sensor_armed = True
        left, top = icon_rect.left, icon_rect.top
        w = max(24, icon_rect.right - icon_rect.left)
        h = max(24, icon_rect.bottom - icon_rect.top)

        def _do_arm() -> None:
            try:
                _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                _user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    left,
                    top,
                    w,
                    h,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                )
            except Exception:
                _log(traceback.format_exc())

        if not self._ui_begin_invoke(_do_arm):
            _do_arm()

    def disarm_sensor(self) -> None:
        with self._lock:
            hwnd = self._sensor_hwnd
            if not hwnd or not self._sensor_armed:
                return
            self._sensor_armed = False

        def _do_disarm() -> None:
            try:
                _user32.ShowWindow(hwnd, SW_HIDE)
            except Exception:
                _log(traceback.format_exc())

        if not self._ui_begin_invoke(_do_disarm):
            _do_disarm()

    def set_tray_icon_id(self, hwnd: Optional[int], uid: Optional[int]) -> None:
        with self._lock:
            self._icon_hwnd = hwnd
            self._icon_uid = uid
            cached = self._cached_icon_center
        rect = _get_tray_icon_rect(hwnd, uid, observed_center=cached)
        if rect is not None:
            cx = (rect.left + rect.right) // 2
            cy = (rect.top + rect.bottom) // 2
            with self._lock:
                if self._cached_icon_center is None:
                    self._cached_icon_center = (cx, cy)
            _log(
                f"Tray icon ready: hwnd={hwnd} uid={uid} "
                f"visual_rect=({rect.left},{rect.top},{rect.right},{rect.bottom}) rtl={_is_rtl_windows()}"
            )
        else:
            _log(
                f"Tray icon ready: hwnd={hwnd} uid={uid} "
                f"(Shell_NotifyIconGetRect unavailable; using MouseMove/Click tracking)"
            )

    def record_icon_cursor(self) -> Optional[Tuple[int, int]]:
        """Called directly from NotifyIcon.MouseMove / MouseClick to remember exact visual icon coords."""
        pos = _get_cursor_pos()
        if pos is not None:
            with self._lock:
                self._cached_icon_center = pos
        return pos

    def _get_effective_icon_rect(self) -> Optional[wintypes.RECT]:
        with self._lock:
            hwnd, uid = self._icon_hwnd, self._icon_uid
            cached = self._cached_icon_center
        rect = _get_tray_icon_rect(hwnd, uid, observed_center=cached)
        if rect is not None:
            return rect
        if cached is not None:
            cx, cy = cached
            half = 20
            return wintypes.RECT(cx - half, cy - half, cx + half, cy + half)
        return None

    def _position_popup_physical(
        self,
        anchor_phys: Optional[Tuple[int, int]],
        show_no_activate: bool = False,
    ) -> None:
        """Move (and optionally show without stealing focus) the tray popup on the WinForms UI thread."""
        def _do_pos() -> None:
            try:
                native = getattr(self.tray_window, "native", None)
                if native is not None and not native.IsDisposed and IS_WINDOWS:
                    hwnd = int(native.Handle.ToInt64())
                    wrect = _get_window_rect(hwnd)
                    pw = (wrect.right - wrect.left) if (wrect and wrect.right > wrect.left) else None
                    ph = (wrect.bottom - wrect.top) if (wrect and wrect.bottom > wrect.top) else None
                    phys_x, phys_y = _compute_popup_phys_pos(anchor_phys, pw, ph)
                    flags = SWP_NOSIZE | SWP_NOACTIVATE
                    if show_no_activate:
                        flags |= SWP_SHOWWINDOW
                        _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    _user32.SetWindowPos(hwnd, HWND_TOPMOST, phys_x, phys_y, 0, 0, flags)
            except Exception:
                _log(traceback.format_exc())

        if not self._ui_begin_invoke(_do_pos):
            _do_pos()

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="TrayDragMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def show_popup(
        self,
        by_drag: bool = False,
        anchor_phys: Optional[Tuple[int, int]] = None,
    ) -> None:
        with self._lock:
            self._hide_after = None
            self._shown_at = time.monotonic()
            if self._visible:
                if not by_drag:
                    self._opened_by_drag = False
                return
            self._visible = True
            self._opened_by_drag = by_drag

        if anchor_phys is None:
            rect = self._get_effective_icon_rect()
            if rect is not None:
                anchor_phys = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)

        try:
            if by_drag:
                # Show WITHOUT stealing focus so Windows Explorer does NOT cancel the active file drag!
                self._position_popup_physical(anchor_phys, show_no_activate=True)
            else:
                self.tray_window.show()
                self._position_popup_physical(anchor_phys, show_no_activate=False)
        except Exception:
            _log(traceback.format_exc())

    def hide_popup(self) -> None:
        with self._lock:
            self._hide_after = None
            self._opened_by_drag = False
            if not self._visible:
                return
            self._visible = False

        def _do_hide() -> None:
            try:
                native = getattr(self.tray_window, "native", None)
                if native is not None and not native.IsDisposed and IS_WINDOWS:
                    _user32.ShowWindow(int(native.Handle.ToInt64()), SW_HIDE)
                else:
                    self.tray_window.hide()
            except Exception:
                _log(traceback.format_exc())

        if not self._ui_begin_invoke(_do_hide):
            _do_hide()

    def toggle_popup(self, anchor_phys: Optional[Tuple[int, int]] = None) -> None:
        with self._lock:
            currently_visible = self._visible
        if currently_visible:
            self.hide_popup()
        else:
            self.show_popup(by_drag=False, anchor_phys=anchor_phys)

    def notify_drop_received(self) -> None:
        """If popup was auto-opened by a tray drag, keep it briefly for toast then hide."""
        with self._lock:
            if self._visible and self._opened_by_drag:
                self._hide_after = time.monotonic() + 1.15

    def _is_click_outside_popup(self, x: int, y: int) -> bool:
        """Return True if (x, y) is outside both the tray popup window and Copypy's tray icon."""
        with self._lock:
            if not self._visible or self._opened_by_drag or self._outgoing_drag:
                return False
            if (time.monotonic() - self._shown_at) < 0.25:
                return False

        native = getattr(self.tray_window, "native", None)
        if native is None or native.IsDisposed:
            return False
        hwnd = int(native.Handle.ToInt64())
        # Don't hide while a modal dialog (SaveFileDialog / File Open picker) owns the popup
        if not ctypes.windll.user32.IsWindowEnabled(hwnd):
            return False

        popup_rect = _get_window_rect(hwnd)
        if popup_rect is not None and _point_in_rect(x, y, popup_rect, pad=2):
            return False

        # Don't hide on clicks directly on Copypy's tray icon (NotifyIcon.MouseClick toggles it)
        icon_rect = self._get_effective_icon_rect()
        if icon_rect is not None and _point_in_rect(x, y, icon_rect, pad=6):
            return False

        return True

    def _run(self) -> None:
        """
        Monitor mouse presses to:
        1. Close the tray popup automatically when clicking outside of it.
        2. Arm the invisible OLE IDropTarget sensor over Copypy's tray icon ONLY while
           dragging from outside the taskbar (0% false triggers on normal mouse holds).
        """
        user32 = ctypes.windll.user32
        pt = wintypes.POINT()
        was_down = False
        was_rdown = False
        drag_from_outside = False

        while not self._stop.is_set():
            time.sleep(0.04)
            try:
                is_down = bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
                is_rdown = bool(user32.GetAsyncKeyState(VK_RBUTTON) & 0x8000)
                if not user32.GetCursorPos(ctypes.byref(pt)):
                    continue
                x, y = pt.x, pt.y

                # Click-outside-to-close for the tray popup (left or right click)
                if (is_down and not was_down) or (is_rdown and not was_rdown):
                    if self._is_click_outside_popup(x, y):
                        self.hide_popup()

                if is_down and not was_down:
                    drag_from_outside = not _is_point_in_any_taskbar(x, y)
                    if drag_from_outside:
                        icon_rect = self._get_effective_icon_rect()
                        if icon_rect is not None:
                            self._arm_sensor(icon_rect)
                elif not is_down and was_down:
                    drag_from_outside = False
                    self.disarm_sensor()
                    with self._lock:
                        if self._visible and self._opened_by_drag and self._hide_after is None:
                            self._hide_after = time.monotonic() + 0.45

                was_down = is_down
                was_rdown = is_rdown

                should_hide = False
                with self._lock:
                    if self._visible and self._hide_after is not None:
                        if time.monotonic() >= self._hide_after:
                            should_hide = True
                            self._hide_after = None
                if should_hide:
                    self.hide_popup()
            except Exception:
                pass


def _pick_local_port(preferred: int = DEFAULT_LOCAL_PORT) -> int:
    """Prefer fixed port 8787 so Tailscale Funnel persists across restarts; fallback to ephemeral port."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", preferred))
            return preferred
    except OSError:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def _wait_for_port(host: str, port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.1)
    return False


class DesktopBridge:
    """
    JS <-> Python bridge exposed at window.pywebview.api.
    CRITICAL: Internal references MUST start with '_' so pywebview does NOT recursively
    introspect them (walking webview.Window.native causes infinite recursion in WinForms!).
    """

    def __init__(self) -> None:
        self._main_window: Optional[webview.Window] = None
        self._drag_monitor: Optional[TrayDragMonitor] = None
        self._runner: Optional["DualServerRunner"] = None
        self._on_top: bool = False

    def toggle_on_top(self) -> bool:
        self._on_top = not self._on_top
        if self._main_window is not None:
            self._main_window.on_top = self._on_top
        return self._on_top

    def minimize_to_tray(self) -> None:
        if self._main_window is not None:
            self._main_window.hide()

    def hide_tray_popup(self) -> None:
        if self._drag_monitor is not None:
            self._drag_monitor.hide_popup()

    def notify_tray_drop(self) -> None:
        if self._drag_monitor is not None:
            self._drag_monitor.notify_drop_received()

    def undock_to_window(self) -> None:
        """Pop out from the locked tray popup into the full movable desktop window."""
        if self._drag_monitor is not None:
            self._drag_monitor.hide_popup()
        if self._main_window is not None:
            self._main_window.show()
            try:
                self._main_window.restore()
            except Exception:
                pass

    def open_received_folder(self) -> None:
        RECEIVED_FILES_DIR.mkdir(parents=True, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(str(RECEIVED_FILES_DIR))  # type: ignore[attr-defined]

    def open_external_url(self, url: str) -> None:
        """Open a trusted https:// URL in the user's default browser (e.g. Tailscale Funnel enable link)."""
        if isinstance(url, str) and url.startswith("https://"):
            if IS_WINDOWS:
                os.startfile(url)  # type: ignore[attr-defined]

    def set_remote_hub(self, remote_url: str, pin: str) -> Dict[str, Any]:
        """Save homeserver fallback URL & pairing key to certs/config.json and apply immediately."""
        clean_url = (remote_url or "").strip().rstrip("/")
        clean_pin = (pin or "").strip()
        if clean_url and not (clean_url.startswith("https://") or clean_url.startswith("http://")):
            clean_url = "https://" + clean_url
        save_client_config(remote_url=clean_url or None, pin=clean_pin or None)
        if self._runner is not None:
            self._runner.switch_remote_hub(clean_url, clean_pin or copypy_app.state.pin)
        return {"ok": True, "remote_url": clean_url}

    def _find_clip(self, clip_id: str) -> Optional[Dict[str, Any]]:
        for item in list(copypy_app.state.history):
            if item.get("id") == clip_id:
                return item
        return None

    def save_clip(self, clip_id: str) -> Dict[str, Any]:
        """Open a native Windows Save As dialog and save the selected clip to disk."""
        item = self._find_clip(clip_id)
        if item is None:
            return {"ok": False, "error": "Clip not found"}

        try:
            raw_bytes, default_name = _extract_clip_bytes(item)
            downloads_dir = Path.home() / "Downloads"
            init_dir = str(downloads_dir if downloads_dir.exists() else Path.home())

            target_path: Optional[str] = None
            if IS_WINDOWS:
                from System import Action  # type: ignore
                from System.Windows.Forms import DialogResult, SaveFileDialog  # type: ignore

                chosen: List[Optional[str]] = [None]
                ext = Path(default_name).suffix.lower()

                ui_form = None
                if self._drag_monitor is not None and self._drag_monitor._visible:
                    ui_form = getattr(self._drag_monitor.tray_window, "native", None)
                if ui_form is None and self._main_window is not None:
                    ui_form = getattr(self._main_window, "native", None)
                if ui_form is None and self._drag_monitor is not None:
                    ui_form = getattr(self._drag_monitor.tray_window, "native", None)

                def _show_dialog() -> None:
                    dlg = SaveFileDialog()
                    dlg.Title = "Save Clip"
                    dlg.InitialDirectory = init_dir
                    dlg.FileName = default_name
                    if ext == ".pdf":
                        dlg.Filter = "PDF Document (*.pdf)|*.pdf|All Files (*.*)|*.*"
                    elif ext == ".zip":
                        dlg.Filter = "ZIP Archive (*.zip)|*.zip|All Files (*.*)|*.*"
                    elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
                        dlg.Filter = f"Image (*{ext})|*{ext}|All Files (*.*)|*.*"
                    elif ext == ".txt":
                        dlg.Filter = "Text File (*.txt)|*.txt|All Files (*.*)|*.*"
                    else:
                        dlg.Filter = "All Files (*.*)|*.*"
                    dlg.OverwritePrompt = True
                    res = dlg.ShowDialog(ui_form) if (ui_form is not None and not ui_form.IsDisposed) else dlg.ShowDialog()
                    if res == DialogResult.OK and dlg.FileName:
                        chosen[0] = str(dlg.FileName)

                if ui_form is not None and not ui_form.IsDisposed:
                    if ui_form.InvokeRequired:
                        ui_form.Invoke(Action(_show_dialog))
                    else:
                        _show_dialog()
                else:
                    _show_dialog()
                target_path = chosen[0]

            if not target_path:
                return {"ok": False, "cancelled": True}

            out = Path(target_path)
            out.write_bytes(raw_bytes)
            return {"ok": True, "path": str(out), "filename": out.name}
        except Exception as exc:
            _log(traceback.format_exc())
            return {"ok": False, "error": str(exc)}

    def copy_clip(self, clip_id: str) -> Dict[str, Any]:
        """Copy any clip (text, image, PDF, ZIP, or file) natively onto the Windows clipboard."""
        item = self._find_clip(clip_id)
        if item is None:
            return {"ok": False, "error": "Clip not found"}
        if not IS_WINDOWS:
            return {"ok": False, "error": "Windows only"}
        try:
            kind = item.get("kind", "text")
            content = item.get("content", "")
            h = None
            if kind == "text":
                h = write_windows_clipboard_text(content)
            elif kind == "image" and content:
                h = write_windows_clipboard_image(content)
            else:
                raw_bytes, default_name = _extract_clip_bytes(item)
                out = save_received_file_safe(
                    raw_bytes=raw_bytes,
                    filename=default_name,
                    fallback=default_name,
                    clip_id=clip_id,
                )
                if kind == "image":
                    h = write_windows_clipboard_image_file(out)
                else:
                    h = write_windows_clipboard_file_path(out)
            if h is None:
                return {"ok": False, "error": "Clipboard busy"}
            if copypy_app.state.watcher is not None:
                copypy_app.state.watcher.mark_self_write(h)
            return {"ok": True, "kind": kind}
        except Exception as exc:
            _log(traceback.format_exc())
            return {"ok": False, "error": str(exc)}

    def open_clip(self, clip_id: str) -> Dict[str, Any]:
        """Save the clip to the received folder and open it in Windows' default app (e.g. PDF viewer)."""
        item = self._find_clip(clip_id)
        if item is None:
            return {"ok": False, "error": "Clip not found"}
        try:
            raw_bytes, default_name = _extract_clip_bytes(item)
            out = save_received_file_safe(
                raw_bytes=raw_bytes,
                filename=default_name,
                fallback=default_name,
                clip_id=clip_id,
            )
            if IS_WINDOWS:
                os.startfile(str(out))  # type: ignore[attr-defined]
            return {"ok": True, "path": str(out)}
        except Exception as exc:
            _log(traceback.format_exc())
            return {"ok": False, "error": str(exc)}

    def start_file_drag(self, clip_id: str, mode: str = "tray") -> Dict[str, Any]:
        """
        Start a native Windows OLE FileDrop drag (CF_HDROP) for an image, PDF, or file
        so the user can drop it directly into File Explorer, Desktop, websites, or any app.
        """
        item = self._find_clip(clip_id)
        if item is None:
            return {"ok": False, "error": "Clip not found"}
        if not IS_WINDOWS:
            return {"ok": False, "error": "Windows only"}

        try:
            raw_bytes, default_name = _extract_clip_bytes(item)
            out = save_received_file_safe(
                raw_bytes=raw_bytes,
                filename=default_name,
                fallback=default_name,
                clip_id=clip_id,
            ).resolve()

            ui_form = None
            if mode == "window" and self._main_window is not None:
                ui_form = getattr(self._main_window, "native", None)
            elif self._drag_monitor is not None:
                ui_form = getattr(self._drag_monitor.tray_window, "native", None)
            if ui_form is None and self._main_window is not None:
                ui_form = getattr(self._main_window, "native", None)

            if ui_form is None or ui_form.IsDisposed:
                return {"ok": False, "error": "No UI window"}

            from System import Action  # type: ignore
            from System.Collections.Specialized import StringCollection  # type: ignore
            from System.Windows.Forms import DataObject, DragDropEffects  # type: ignore

            if self._drag_monitor is not None:
                self._drag_monitor.set_outgoing_drag(True)

            result_effect: List[str] = ["None"]

            def _do_ole_drag() -> None:
                try:
                    # Only enter OLE DoDragDrop if Left Mouse Button is still held down
                    if not (_user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000):
                        result_effect[0] = "Released"
                        return
                    # Release Edge WebView2's mouse capture so Windows OLE cleanly takes over
                    _user32.ReleaseCapture()
                    sc = StringCollection()
                    sc.Add(str(out))
                    data_obj = DataObject()
                    data_obj.SetFileDropList(sc)
                    eff = ui_form.DoDragDrop(data_obj, DragDropEffects.Copy)
                    result_effect[0] = str(eff)
                except Exception:
                    _log(traceback.format_exc())

            try:
                if ui_form.InvokeRequired:
                    ui_form.Invoke(Action(_do_ole_drag))
                else:
                    _do_ole_drag()
            finally:
                if self._drag_monitor is not None:
                    self._drag_monitor.set_outgoing_drag(False)

            return {"ok": True, "effect": result_effect[0], "filename": out.name}
        except Exception as exc:
            if self._drag_monitor is not None:
                self._drag_monitor.set_outgoing_drag(False)
            _log(traceback.format_exc())
            return {"ok": False, "error": str(exc)}


class DualServerRunner:
    """
    Runs Copypy in Local-First Hybrid Mode on a single shared asyncio event loop:
    - ALWAYS runs the Local LAN HTTPS server (0.0.0.0:8443) + HTTP cert helper (:8000)
      + localhost UI server (127.0.0.1:8787) + Windows ClipboardWatcher so iPad/devices
      on the same Wi-Fi connect locally by default with zero internet dependency.
    - When a remote homeserver URL is configured (certs/config.json or --connect), ALSO
      runs an outbound RemoteHubBridge (wss://) in parallel so devices automatically fall
      back to the homeserver whenever local LAN isn't reachable — and keep working locally
      without interruption whenever the homeserver is down!
    """

    def __init__(
        self,
        https_port: int,
        http_helper_port: int,
        local_ui_port: int,
        use_https: bool,
        pin_override: Optional[str],
        no_watch: bool,
        use_funnel: bool = True,
        remote_url: Optional[str] = None,
        device_name: Optional[str] = None,
    ) -> None:
        self.https_port = https_port
        self.http_helper_port = http_helper_port
        self.local_ui_port = local_ui_port
        self.use_https = use_https
        self.pin_override = pin_override
        self.no_watch = no_watch
        self.use_funnel = use_funnel
        self.remote_url = (remote_url or "").strip().rstrip("/") or None
        self.device_name = device_name
        self.lan_server: Optional[uvicorn.Server] = None
        self.local_server: Optional[uvicorn.Server] = None
        self.helper_server = None
        self._bridge: Optional[RemoteHubBridge] = None
        self._bridge_task: Optional[asyncio.Task] = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def start(self) -> None:
        copypy_app.state.pc_watch_enabled = IS_WINDOWS and (not self.no_watch)
        copypy_app.state.https_enabled = self.use_https
        copypy_app.state.port = self.https_port
        copypy_app.state.local_server_active = True

        ts_quick = get_tailscale_status() if (self.use_funnel and not self.remote_url) else None
        require_strong = bool(self.remote_url or (self.use_funnel and ts_quick and ts_quick.installed))
        copypy_app.state.pin = copypy_app.load_or_create_pin(
            self.pin_override,
            require_strong=require_strong,
        )

        if self.remote_url:
            copypy_app.state.remote_hub_url = self.remote_url
            copypy_app.state.public_url = self.remote_url
            copypy_app.state.funnel_active = True
        elif ts_quick and ts_quick.public_url:
            copypy_app.state.public_url = ts_quick.public_url
            copypy_app.state.funnel_active = ts_quick.funnel_active

        ssl_certfile: Optional[str] = None
        ssl_keyfile: Optional[str] = None

        if self.use_https:
            cert_path, key_path, _, local_ips = ensure_certificates()
            copypy_app.state.local_ips = local_ips
            ssl_certfile = str(cert_path)
            ssl_keyfile = str(key_path)
            self.helper_server = copypy_app._start_http_cert_helper(
                self.http_helper_port, self.https_port
            )
            if self.helper_server is not None:
                copypy_app.state.http_helper_port = self.http_helper_port
        else:
            copypy_app.state.local_ips = get_local_ips()

        lan_config = uvicorn.Config(
            copypy_app.app,
            host="0.0.0.0",
            port=self.https_port,
            ssl_certfile=ssl_certfile,
            ssl_keyfile=ssl_keyfile,
            lifespan="off",
            ws_max_size=copypy_app.MAX_PAYLOAD_BYTES,
            log_level="warning",
        )
        local_config = uvicorn.Config(
            copypy_app.app,
            host="127.0.0.1",
            port=self.local_ui_port,
            lifespan="on",  # Starts Windows ClipboardWatcher once
            ws_max_size=copypy_app.MAX_PAYLOAD_BYTES,
            log_level="warning",
        )
        self.lan_server = uvicorn.Server(lan_config)
        self.local_server = uvicorn.Server(local_config)
        self.lan_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self.local_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        if self.remote_url:
            self._bridge = RemoteHubBridge(
                remote_url=self.remote_url,
                pin=copypy_app.state.pin,
                device_name=self.device_name,
                lan_url=copypy_app.state.lan_url(),
            )
            _log(
                f"Started in Hybrid Mode (Local: {copypy_app.state.lan_url()} + Fallback Hub: {self.remote_url})"
            )
        else:
            _log(f"Started in Local Mode ({copypy_app.state.lan_url()})")

        self._thread = threading.Thread(target=self._run_loop, name="CopypyServer", daemon=True)
        self._thread.start()

        if self.use_funnel and not self.remote_url:
            threading.Thread(target=self._setup_funnel_bg, name="FunnelSetup", daemon=True).start()

    def switch_remote_hub(self, remote_url: str, pin: str) -> None:
        """Hot-switch (or disable) the fallback remote homeserver hub while keeping local LAN active."""
        clean_url = (remote_url or "").strip().rstrip("/") or None
        self.remote_url = clean_url
        if pin.strip():
            copypy_app.state.pin = pin.strip()
        copypy_app.state.remote_hub_url = clean_url
        if clean_url:
            copypy_app.state.public_url = clean_url
            copypy_app.state.funnel_active = True
        else:
            copypy_app.state.public_url = None
            copypy_app.state.funnel_active = False
            copypy_app.state.remote_connected = False
            copypy_app.state.remote_devices = None
            copypy_app.state.remote_forward_clip = None
            copypy_app.state.remote_forward_clear = None

        async def _restart_bridge() -> None:
            if self._bridge is not None:
                self._bridge.stop()
                self._bridge = None
            if self._bridge_task is not None and not self._bridge_task.done():
                self._bridge_task.cancel()
                try:
                    await self._bridge_task
                except Exception:
                    pass
                self._bridge_task = None
            if self.remote_url:
                self._bridge = RemoteHubBridge(
                    remote_url=self.remote_url,
                    pin=copypy_app.state.pin,
                    device_name=self.device_name,
                    lan_url=copypy_app.state.lan_url(),
                )
                self._bridge_task = asyncio.create_task(self._bridge.run())
            await copypy_app.state.broadcast(
                {"type": "server_info", "server_info": copypy_app.state.server_info_payload()}
            )
            await copypy_app.state.broadcast(
                {"type": "devices", "devices": copypy_app.state.device_list()}
            )

        if self._loop is not None and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(_restart_bridge(), self._loop)

    def _setup_funnel_bg(self) -> None:
        """Start Tailscale and bind Tailscale Funnel to our fixed local port in the background."""
        try:
            st = ensure_tailscale_funnel(self.local_ui_port, auto_start_tailscale=True)
            copypy_app.state.public_url = st.public_url
            copypy_app.state.funnel_active = st.funnel_active
            copypy_app.state.funnel_enable_url = st.enable_url
            if st.funnel_active and st.public_url:
                _log(f"Tailscale Funnel active: {st.public_url} -> 127.0.0.1:{self.local_ui_port}")
            elif st.enable_url:
                _log(f"Tailscale Funnel needs 1-click enable: {st.enable_url}")
            if self._loop is not None and not self._loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    copypy_app.state.broadcast(
                        {"type": "server_info", "server_info": copypy_app.state.server_info_payload()}
                    ),
                    self._loop,
                )
        except Exception:
            _log(traceback.format_exc())

    def _run_loop(self) -> None:
        async def _serve_all() -> None:
            self._loop = asyncio.get_running_loop()
            tasks = []
            if self.lan_server is not None:
                tasks.append(asyncio.create_task(self.lan_server.serve()))
            if self.local_server is not None:
                tasks.append(asyncio.create_task(self.local_server.serve()))
            if self._bridge is not None:
                self._bridge_task = asyncio.create_task(self._bridge.run())
                tasks.append(self._bridge_task)
            await asyncio.gather(*tasks, return_exceptions=True)

        asyncio.run(_serve_all())

    def stop(self) -> None:
        if self._bridge is not None and self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._bridge.stop)
            except Exception:
                pass
        if self.lan_server is not None:
            self.lan_server.should_exit = True
        if self.local_server is not None:
            self.local_server.should_exit = True
        if self.helper_server is not None:
            try:
                self.helper_server.shutdown()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.5)


def _format_hud_size(size_bytes: Any) -> str:
    try:
        b = int(size_bytes or 0)
    except Exception:
        return ""
    if b <= 0:
        return ""
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b / (1024 * 1024):.1f} MB"


def _format_receive_hud_text(item: Dict[str, Any], status: str = "copied") -> Tuple[str, str]:
    """Build concise (title, subtitle) strings for the floating receive indicator pill."""
    raw_source = str(item.get("source") or "iPad").strip()
    if raw_source.lower().startswith("ipad"):
        source = "iPad"
    elif raw_source.lower().startswith("iphone"):
        source = "iPhone"
    else:
        source = raw_source[:24] or "Remote"

    if status == "downloading":
        title = f"Receiving from {source}…"
    elif status == "received":
        title = f"Received from {source}"
    else:
        title = f"Copied from {source}"

    kind = str(item.get("kind") or "text")
    size_str = _format_hud_size(item.get("size_bytes"))
    if kind == "text":
        snippet = " ".join(str(item.get("content") or "").split())
        subtitle = (snippet[:48] + "…") if len(snippet) > 48 else (snippet or "Text copied")
    elif kind == "image":
        w, h = item.get("width"), item.get("height")
        dims = f"{w}×{h}" if (w and h) else size_str
        subtitle = f"Image · {dims}" if dims else "Image"
    elif kind == "pdf":
        fname = str(item.get("filename") or "document.pdf")
        subtitle = f"{fname} · {size_str}" if size_str else fname
    else:
        fname = str(item.get("filename") or "file")
        subtitle = f"{fname} · {size_str}" if size_str else fname
    return (title, subtitle)


class ReceiveIndicatorHUD:
    """
    Smooth, per-pixel alpha layered floating HUD pill (UpdateLayeredWindow + 32-bit PArgb)
    shown briefly at the top-center of whichever monitor the mouse cursor is on whenever a
    clip arrives from iPad / another device.
    True anti-aliased rounded corners + soft drop shadow + crisp text on every DPI,
    100% click-through, never steals focus, and makes zero sound.
    """

    LOGICAL_W = 304
    LOGICAL_H = 56
    SHADOW_PAD = 12
    TARGET_OPACITY = 0.96

    def __init__(self) -> None:
        self._ui_form = None
        self._hud = None
        self._hud_hwnd: Optional[int] = None
        self._anim_timer = None
        self._title: str = ""
        self._subtitle: str = ""
        self._status: str = "copied"
        self._phase: str = "hidden"  # "hidden" | "fade_in" | "hold" | "fade_out"
        self._hold_until: float = 0.0
        self._opacity: float = 0.0
        self._scale: float = 1.0
        self._target_pos: Tuple[int, int, int, int] = (0, 0, 328, 80)
        self._slide_progress: float = 1.0
        self._current_bmp = None
        self._render_fn = None
        self._present_fn = None
        self._refs: List[Any] = []

    def attach_to_ui_form(self, ui_form) -> None:
        """Create the hidden per-pixel layered HUD Form on the WinForms STA UI thread."""
        if not IS_WINDOWS or ui_form is None:
            return
        self._ui_form = ui_form

        from System import Action  # type: ignore
        from System.Drawing import (  # type: ignore
            Bitmap,
            Color,
            Font,
            FontStyle,
            Graphics,
            GraphicsUnit,
            Pen,
            Point,
            RectangleF,
            Size,
            SolidBrush,
            StringFormat,
            StringFormatFlags,
            StringTrimming,
        )
        from System.Drawing.Drawing2D import (  # type: ignore
            CompositingQuality,
            GraphicsPath,
            InterpolationMode,
            LineCap,
            LineJoin,
            PixelOffsetMode,
            SmoothingMode,
        )
        from System.Drawing.Imaging import PixelFormat  # type: ignore
        from System.Drawing.Text import TextRenderingHint  # type: ignore
        from System.Windows.Forms import (  # type: ignore
            Form,
            FormBorderStyle,
            FormStartPosition,
            Timer,
        )

        def _create() -> None:
            try:
                hud = Form()
                hud.FormBorderStyle = getattr(FormBorderStyle, "None")
                hud.ShowInTaskbar = False
                hud.StartPosition = FormStartPosition.Manual
                hud.Size = Size(1, 1)
                hud.Location = Point(-10000, -10000)

                hwnd = int(hud.Handle.ToInt64())
                ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                new_ex = (
                    (ex & ~WS_EX_APPWINDOW)
                    | WS_EX_TOOLWINDOW
                    | WS_EX_NOACTIVATE
                    | WS_EX_TRANSPARENT
                    | WS_EX_TOPMOST
                    | WS_EX_LAYERED
                )
                _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_ex)
                _user32.ShowWindow(hwnd, SW_HIDE)

                def _rounded_rect_path(x: float, y: float, w: float, h: float, r: float):
                    path = GraphicsPath()
                    d = r * 2.0
                    path.AddArc(x, y, d, d, 180.0, 90.0)
                    path.AddArc(x + w - d, y, d, d, 270.0, 90.0)
                    path.AddArc(x + w - d, y + h - d, d, d, 0.0, 90.0)
                    path.AddArc(x, y + h - d, d, d, 90.0, 90.0)
                    path.CloseFigure()
                    return path

                sf = StringFormat()
                sf.Trimming = StringTrimming.EllipsisCharacter
                sf.FormatFlags = StringFormatFlags.NoWrap

                def _render_bitmap(sc: float, title: str, subtitle: str, status: str):
                    """Render a silky-smooth 32-bit premultiplied ARGB pill bitmap with soft shadow."""
                    pad = int(round(self.SHADOW_PAD * sc))
                    pill_w = int(round(self.LOGICAL_W * sc))
                    pill_h = int(round(self.LOGICAL_H * sc))
                    total_w = pill_w + pad * 2
                    total_h = pill_h + pad * 2

                    bmp = Bitmap(total_w, total_h, PixelFormat.Format32bppPArgb)
                    g = Graphics.FromImage(bmp)
                    try:
                        g.Clear(Color.FromArgb(0, 0, 0, 0))
                        g.SmoothingMode = SmoothingMode.HighQuality
                        g.PixelOffsetMode = PixelOffsetMode.HighQuality
                        g.CompositingQuality = CompositingQuality.HighQuality
                        g.InterpolationMode = InterpolationMode.HighQualityBicubic
                        g.TextRenderingHint = TextRenderingHint.AntiAlias

                        px = float(pad)
                        py = float(pad)
                        pw = float(pill_w)
                        ph = float(pill_h)
                        rad = 15.0 * sc

                        # Soft multi-pass drop shadow (true per-pixel alpha, zero jaggedness!)
                        for spread, dy, alpha in ((6.0, 4.0, 14), (4.0, 3.0, 22), (2.0, 1.5, 32)):
                            sp = spread * sc
                            spath = _rounded_rect_path(
                                px - sp * 0.5,
                                py + dy * sc - sp * 0.25,
                                pw + sp,
                                ph + sp * 0.65,
                                rad + sp * 0.35,
                            )
                            sbrush = SolidBrush(Color.FromArgb(alpha, 2, 6, 23))
                            g.FillPath(sbrush, spath)
                            sbrush.Dispose()
                            spath.Dispose()

                        # Main deep slate pill body
                        is_copied = status == "copied"
                        body_path = _rounded_rect_path(px, py, pw, ph, rad)
                        bg_brush = SolidBrush(Color.FromArgb(248, 15, 23, 42))
                        g.FillPath(bg_brush, body_path)
                        bg_brush.Dispose()

                        # Crisp anti-aliased accent border
                        border_color = (
                            Color.FromArgb(225, 16, 185, 129)
                            if is_copied
                            else Color.FromArgb(225, 59, 130, 246)
                        )
                        border_pen = Pen(border_color, max(1.5, 1.6 * sc))
                        inset_path = _rounded_rect_path(
                            px + 0.8 * sc,
                            py + 0.8 * sc,
                            pw - 1.6 * sc,
                            ph - 1.6 * sc,
                            max(2.0, rad - 0.8 * sc),
                        )
                        g.DrawPath(border_pen, inset_path)
                        border_pen.Dispose()
                        inset_path.Dispose()
                        body_path.Dispose()

                        # Glowing circle badge + crisp rounded checkmark / download arrow
                        badge_d = 24.0 * sc
                        halo_d = 34.0 * sc
                        cx = px + 26.0 * sc
                        cy = py + ph / 2.0
                        halo_color = (
                            Color.FromArgb(52, 16, 185, 129)
                            if is_copied
                            else Color.FromArgb(52, 59, 130, 246)
                        )
                        dot_color = (
                            Color.FromArgb(255, 16, 185, 129)
                            if is_copied
                            else Color.FromArgb(255, 59, 130, 246)
                        )
                        hb = SolidBrush(halo_color)
                        db = SolidBrush(dot_color)
                        g.FillEllipse(hb, cx - halo_d / 2.0, cy - halo_d / 2.0, halo_d, halo_d)
                        g.FillEllipse(db, cx - badge_d / 2.0, cy - badge_d / 2.0, badge_d, badge_d)
                        hb.Dispose()
                        db.Dispose()

                        icon_pen = Pen(Color.FromArgb(255, 255, 255, 255), max(1.8, 2.2 * sc))
                        icon_pen.StartCap = LineCap.Round
                        icon_pen.EndCap = LineCap.Round
                        icon_pen.LineJoin = LineJoin.Round
                        if is_copied:
                            chk = GraphicsPath()
                            chk.AddLine(cx - 5.0 * sc, cy + 0.3 * sc, cx - 1.4 * sc, cy + 4.0 * sc)
                            chk.AddLine(cx - 1.4 * sc, cy + 4.0 * sc, cx + 5.4 * sc, cy - 3.6 * sc)
                            g.DrawPath(icon_pen, chk)
                            chk.Dispose()
                        else:
                            g.DrawLine(icon_pen, cx, cy - 5.0 * sc, cx, cy + 4.2 * sc)
                            arr = GraphicsPath()
                            arr.AddLine(cx - 3.8 * sc, cy + 0.8 * sc, cx, cy + 4.6 * sc)
                            arr.AddLine(cx, cy + 4.6 * sc, cx + 3.8 * sc, cy + 0.8 * sc)
                            g.DrawPath(icon_pen, arr)
                            arr.Dispose()
                        icon_pen.Dispose()

                        # Anti-aliased typography (zero ClearType fringes!)
                        title_font = Font("Segoe UI", float(13.8 * sc), FontStyle.Bold, GraphicsUnit.Pixel)
                        sub_font = Font("Segoe UI", float(11.8 * sc), FontStyle.Regular, GraphicsUnit.Pixel)
                        tb = SolidBrush(Color.FromArgb(255, 248, 250, 252))
                        sb = SolidBrush(Color.FromArgb(255, 148, 163, 184))
                        text_x = px + 48.0 * sc
                        text_w = max(50.0, pw - 48.0 * sc - 14.0 * sc)
                        g.DrawString(title, title_font, tb, RectangleF(text_x, py + 9.5 * sc, text_w, 20.0 * sc), sf)
                        g.DrawString(subtitle, sub_font, sb, RectangleF(text_x, py + 29.5 * sc, text_w, 18.0 * sc), sf)
                        tb.Dispose()
                        sb.Dispose()
                        title_font.Dispose()
                        sub_font.Dispose()
                    finally:
                        g.Dispose()
                    return bmp

                def _present_layered(bmp, x: int, y: int, opacity: float) -> None:
                    """Push 32-bit premultiplied ARGB bitmap directly to Windows DWM via UpdateLayeredWindow."""
                    if bmp is None or not hwnd:
                        return
                    alpha = max(0, min(255, int(round(opacity * 255.0))))
                    screen_dc = _user32.GetDC(None)
                    mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
                    hbitmap = int(bmp.GetHbitmap(Color.FromArgb(0, 0, 0, 0)).ToInt64())
                    old_obj = _gdi32.SelectObject(mem_dc, hbitmap)
                    try:
                        pt_dst = wintypes.POINT(int(x), int(y))
                        sz = _SIZE(int(bmp.Width), int(bmp.Height))
                        pt_src = wintypes.POINT(0, 0)
                        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, alpha, AC_SRC_ALPHA)
                        _user32.UpdateLayeredWindow(
                            hwnd,
                            screen_dc,
                            ctypes.byref(pt_dst),
                            ctypes.byref(sz),
                            mem_dc,
                            ctypes.byref(pt_src),
                            0,
                            ctypes.byref(blend),
                            ULW_ALPHA,
                        )
                    finally:
                        _gdi32.SelectObject(mem_dc, old_obj)
                        _gdi32.DeleteObject(hbitmap)
                        _gdi32.DeleteDC(mem_dc)
                        _user32.ReleaseDC(None, screen_dc)

                anim_timer = Timer()
                anim_timer.Interval = 16  # ~60 fps silky slide + fade

                def _on_tick(_s, _e) -> None:
                    now = time.monotonic()
                    tx, ty, tw, th = self._target_pos
                    if self._phase == "fade_in":
                        self._opacity = min(self.TARGET_OPACITY, self._opacity + 0.14)
                        self._slide_progress = min(1.0, self._slide_progress + 0.18)
                        ease = 1.0 - (1.0 - self._slide_progress) ** 2
                        offset_y = int(round((1.0 - ease) * (-16.0 * self._scale)))
                        _present_layered(self._current_bmp, tx, ty + offset_y, self._opacity)
                        if self._opacity >= self.TARGET_OPACITY and self._slide_progress >= 1.0:
                            self._phase = "hold"
                    elif self._phase == "hold":
                        if now >= self._hold_until:
                            self._phase = "fade_out"
                    elif self._phase == "fade_out":
                        self._opacity = max(0.0, self._opacity - 0.07)
                        _present_layered(self._current_bmp, tx, ty, self._opacity)
                        if self._opacity <= 0.0:
                            self._phase = "hidden"
                            anim_timer.Stop()
                            _user32.ShowWindow(hwnd, SW_HIDE)
                    else:
                        anim_timer.Stop()

                anim_timer.Tick += _on_tick

                self._hud = hud
                self._hud_hwnd = hwnd
                self._anim_timer = anim_timer
                self._render_fn = _render_bitmap
                self._present_fn = _present_layered
                self._refs.extend([hud, anim_timer, _on_tick, _render_bitmap, _present_layered, sf])
            except Exception:
                _log(traceback.format_exc())

        if ui_form.InvokeRequired:
            ui_form.Invoke(Action(_create))
        else:
            _create()

    def show_clip(self, item: Dict[str, Any], status: str = "copied") -> None:
        """Thread-safe: display or update the silky anti-aliased indicator pill without stealing focus."""
        if not IS_WINDOWS or self._ui_form is None or self._hud is None or not self._hud_hwnd:
            return
        title, subtitle = _format_receive_hud_text(item, status=status)
        hold_sec = 8.0 if status == "downloading" else 3.2

        from System import Action  # type: ignore

        def _show() -> None:
            try:
                if self._hud is None or self._hud.IsDisposed or not self._hud_hwnd or self._render_fn is None:
                    return
                self._title = title
                self._subtitle = subtitle
                self._status = status
                self._hold_until = time.monotonic() + hold_sec

                # Place at TOP-CENTER of whichever monitor the mouse cursor is currently on
                cursor = _get_cursor_pos()
                if cursor is not None:
                    (w_left, w_top, w_right, _w_bottom), scale = _get_monitor_work_area_and_scale(
                        cursor[0], cursor[1]
                    )
                else:
                    w_left, w_top, w_right, _w_bottom = _get_primary_work_area()
                    scale = _get_primary_dpi_scale()

                self._scale = scale
                new_bmp = self._render_fn(scale, title, subtitle, status)
                old_bmp = self._current_bmp
                self._current_bmp = new_bmp
                if old_bmp is not None:
                    try:
                        old_bmp.Dispose()
                    except Exception:
                        pass

                tw, th = int(new_bmp.Width), int(new_bmp.Height)
                pad = int(round(self.SHADOW_PAD * scale))
                top_margin = max(14, int(round(18 * scale)))
                px = w_left + max(0, (w_right - w_left - tw) // 2)
                py = w_top + top_margin - pad
                self._target_pos = (px, py, tw, th)

                if self._phase == "hidden":
                    self._opacity = 0.0
                    self._slide_progress = 0.0
                    self._phase = "fade_in"
                    start_y = py - int(round(16.0 * scale))
                elif self._phase == "fade_out":
                    self._phase = "fade_in"
                    self._slide_progress = 1.0
                    start_y = py
                else:
                    self._slide_progress = 1.0
                    start_y = py

                if self._present_fn is not None:
                    self._present_fn(self._current_bmp, px, start_y, max(0.05, self._opacity))
                _user32.SetWindowPos(
                    self._hud_hwnd,
                    HWND_TOPMOST,
                    px,
                    start_y,
                    tw,
                    th,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                )
                if self._anim_timer is not None:
                    self._anim_timer.Start()
            except Exception:
                _log(traceback.format_exc())

        try:
            if not self._ui_form.IsDisposed:
                if self._ui_form.InvokeRequired:
                    self._ui_form.BeginInvoke(Action(_show))
                else:
                    _show()
        except Exception:
            _log(traceback.format_exc())

    def dispose(self) -> None:
        if self._ui_form is None or self._hud is None:
            return
        try:
            from System import Action  # type: ignore

            def _cleanup() -> None:
                if self._anim_timer is not None:
                    self._anim_timer.Stop()
                    self._anim_timer.Dispose()
                    self._anim_timer = None
                if self._current_bmp is not None:
                    try:
                        self._current_bmp.Dispose()
                    except Exception:
                        pass
                    self._current_bmp = None
                if self._hud is not None:
                    self._hud.Dispose()
                    self._hud = None
                self._hud_hwnd = None

            if not self._ui_form.IsDisposed:
                if self._ui_form.InvokeRequired:
                    self._ui_form.Invoke(Action(_cleanup))
                else:
                    _cleanup()
        except Exception:
            pass


class NativeWinFormsTray:
    """
    Native .NET WinForms NotifyIcon living directly on pywebview's WinForms UI thread.
    Zero cross-thread deadlocks, instant left-click toggle, native right-click menu,
    and direct MouseMove/MouseClick coordinate capture for exact popup alignment.
    """

    def __init__(
        self,
        tooltip: str,
        on_left_click,
        on_open_window,
        on_quit,
        on_icon_ready=None,
        on_mouse_move=None,
    ) -> None:
        self.tooltip = tooltip
        self.on_left_click = on_left_click
        self.on_open_window = on_open_window
        self.on_quit = on_quit
        self.on_icon_ready = on_icon_ready
        self.on_mouse_move = on_mouse_move
        self.on_file_hover_ready = None
        self.on_direct_file_drop = None
        self.on_sensor_ready = None
        self._notify_icon = None
        self._sensor_form = None
        self._dwell_timer = None
        self._form = None
        # Hold strong Python references to every .NET object & event delegate so GC never frees them!
        self._refs: List[Any] = []

    def attach_to_webview(self, target_window: webview.Window) -> None:
        import clr  # type: ignore
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System import Action  # type: ignore
        from System.Drawing import Bitmap, Color, Icon, Point, Size  # type: ignore
        from System.Windows.Forms import (  # type: ignore
            Application,
            ContextMenuStrip,
            DataFormats,
            DragDropEffects,
            Form,
            FormBorderStyle,
            FormStartPosition,
            MouseButtons,
            NotifyIcon,
            Timer,
            ToolStripMenuItem,
            ToolStripSeparator,
            UnhandledExceptionMode,
        )
        from webview.platforms import winforms  # type: ignore

        form = None
        for _ in range(50):
            form = winforms.BrowserView.instances.get(target_window.uid)
            if form is not None:
                break
            time.sleep(0.05)

        if form is None:
            _log("Could not find WinForms BrowserView instance for tray icon")
            return

        self._form = form

        def _create_on_ui_thread() -> None:
            try:
                # Prevent unhandled WinForms UI exceptions from silently killing the app
                def _on_ui_exception(_s, e) -> None:
                    _log(f"WinForms ThreadException: {getattr(e, 'Exception', e)}")

                try:
                    Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException)
                except Exception:
                    pass
                Application.ThreadException += _on_ui_exception
                self._refs.append(_on_ui_exception)

                ni = NotifyIcon()
                ni.Text = self.tooltip[:63]
                if ICON_PATH.exists():
                    bmp = Bitmap(str(ICON_PATH))
                    ico = Icon.FromHandle(bmp.GetHicon())
                    ni.Icon = ico
                    self._refs.extend([bmp, ico])

                menu = ContextMenuStrip()

                def _click_popup(_s, _e) -> None:
                    self.on_left_click(_get_cursor_pos())

                def _click_win(_s, _e) -> None:
                    self.on_open_window()

                def _click_quit(_s, _e) -> None:
                    self.on_quit()

                item_popup = ToolStripMenuItem("Open Tray Popup")
                item_popup.Click += _click_popup
                menu.Items.Add(item_popup)

                item_win = ToolStripMenuItem("Open Movable Window")
                item_win.Click += _click_win
                menu.Items.Add(item_win)

                item_startup = ToolStripMenuItem("Run at Windows Startup")
                item_startup.CheckOnClick = True
                item_startup.Checked = _is_startup_enabled()

                def _click_startup(_s, _e) -> None:
                    item_startup.Checked = _set_startup_enabled(bool(item_startup.Checked))

                item_startup.Click += _click_startup
                menu.Items.Add(item_startup)

                sep = ToolStripSeparator()
                menu.Items.Add(sep)

                item_quit = ToolStripMenuItem("Quit")
                item_quit.Click += _click_quit
                menu.Items.Add(item_quit)

                ni.ContextMenuStrip = menu

                def _on_mouse_click(_sender, args) -> None:
                    if args.Button == MouseButtons.Left:
                        pos = self.on_mouse_move() if self.on_mouse_move else _get_cursor_pos()
                        self.on_left_click(pos)

                def _on_mouse_move(_sender, _args) -> None:
                    if self.on_mouse_move is not None:
                        self.on_mouse_move()

                ni.MouseClick += _on_mouse_click
                ni.MouseMove += _on_mouse_move
                ni.Visible = True
                self._notify_icon = ni
                self._refs.extend(
                    [
                        menu,
                        item_popup,
                        item_win,
                        item_startup,
                        sep,
                        item_quit,
                        _click_popup,
                        _click_win,
                        _click_startup,
                        _click_quit,
                        _on_mouse_click,
                        _on_mouse_move,
                    ]
                )

                # Extract NotifyIcon's Win32 (hWnd, uID) for exact Shell_NotifyIconGetRect hit-testing
                if self.on_icon_ready is not None:
                    try:
                        from System.Reflection import BindingFlags  # type: ignore

                        flags = BindingFlags.NonPublic | BindingFlags.Instance
                        ni_type = ni.GetType()
                        win_field = ni_type.GetField("window", flags) or ni_type.GetField("_window", flags)
                        id_field = ni_type.GetField("id", flags) or ni_type.GetField("_id", flags)
                        win_obj = win_field.GetValue(ni) if win_field is not None else None
                        uid_val = id_field.GetValue(ni) if id_field is not None else None
                        hwnd_val = int(win_obj.Handle.ToInt64()) if win_obj is not None else None
                        if hwnd_val and uid_val is not None:
                            self.on_icon_ready(hwnd_val, int(uid_val))
                    except Exception:
                        _log(traceback.format_exc())

                # Create an invisible OLE IDropTarget sensor on the STA UI thread.
                # It stays hidden until a drag starts outside the taskbar, and ONLY reacts
                # when Windows OLE confirms real files (DataFormats.FileDrop) are being carried.
                sensor = Form()
                sensor.FormBorderStyle = getattr(FormBorderStyle, "None")
                sensor.ShowInTaskbar = False
                sensor.TopMost = True
                sensor.AllowDrop = True
                sensor.StartPosition = FormStartPosition.Manual
                sensor.BackColor = Color.Black
                sensor.Opacity = 0.01
                sensor.Size = Size(40, 60)
                sensor.Location = Point(-10000, -10000)

                dwell_timer = Timer()
                dwell_timer.Interval = int(HOVER_DWELL_SECONDS * 1000)

                def _on_dwell_tick(_s, _e) -> None:
                    dwell_timer.Stop()
                    if self.on_file_hover_ready is not None:
                        self.on_file_hover_ready()

                dwell_timer.Tick += _on_dwell_tick

                def _on_drag_enter(_s, args) -> None:
                    if args.Data is not None and args.Data.GetDataPresent(DataFormats.FileDrop):
                        args.Effect = DragDropEffects.Copy
                        dwell_timer.Stop()
                        dwell_timer.Start()
                    else:
                        args.Effect = getattr(DragDropEffects, "None")

                def _on_drag_leave(_s, _e) -> None:
                    dwell_timer.Stop()

                def _on_drag_drop(_s, args) -> None:
                    dwell_timer.Stop()
                    if args.Data is not None and args.Data.GetDataPresent(DataFormats.FileDrop):
                        raw_paths = args.Data.GetData(DataFormats.FileDrop)
                        paths = [str(p) for p in raw_paths] if raw_paths is not None else []
                        if paths and self.on_direct_file_drop is not None:
                            self.on_direct_file_drop(paths)

                sensor.DragEnter += _on_drag_enter
                sensor.DragLeave += _on_drag_leave
                sensor.DragDrop += _on_drag_drop

                sensor_hwnd = int(sensor.Handle.ToInt64())
                _user32.ShowWindow(sensor_hwnd, SW_HIDE)
                self._sensor_form = sensor
                self._dwell_timer = dwell_timer
                self._refs.extend([_on_dwell_tick, _on_drag_enter, _on_drag_leave, _on_drag_drop])
                if self.on_sensor_ready is not None:
                    self.on_sensor_ready(sensor_hwnd)
            except Exception:
                _log(traceback.format_exc())

        form.Invoke(Action(_create_on_ui_thread))

    def dispose(self) -> None:
        if self._notify_icon is None or self._form is None:
            return
        try:
            from System import Action  # type: ignore

            def _cleanup() -> None:
                if self._dwell_timer is not None:
                    self._dwell_timer.Stop()
                    self._dwell_timer.Dispose()
                    self._dwell_timer = None
                if self._sensor_form is not None:
                    self._sensor_form.Dispose()
                    self._sensor_form = None
                if self._notify_icon is not None:
                    self._notify_icon.Visible = False
                    self._notify_icon.Dispose()
                    self._notify_icon = None

            if self._form.InvokeRequired:
                self._form.Invoke(Action(_cleanup))
            else:
                _cleanup()
        except Exception:
            pass


def main() -> None:
    _install_crash_handlers()
    webview.settings["ALLOW_DOWNLOADS"] = True

    parser = argparse.ArgumentParser(description="Copypy — Compact Windows Desktop App")
    parser.add_argument("--connect", type=str, default=None, help="Connect to a central homeserver hub URL (e.g. https://homeserver.tail6524f4.ts.net) and save to config")
    parser.add_argument("--local", action="store_true", help="Clear saved homeserver hub and run standalone on this PC")
    parser.add_argument("--device-name", type=str, default=None, help="Display name for this PC (default: hostname)")
    parser.add_argument("--port", type=int, default=8443, help="LAN HTTPS port for iPad (default: 8443)")
    parser.add_argument("--http-port", type=int, default=8000, help="HTTP cert helper port (default: 8000)")
    parser.add_argument("--local-port", type=int, default=DEFAULT_LOCAL_PORT, help="Fixed localhost port for UI & Tailscale Funnel (default: 8787)")
    parser.add_argument("--http", action="store_true", help="Disable HTTPS on LAN server")
    parser.add_argument("--no-funnel", action="store_true", help="Disable automatic Tailscale Funnel setup")
    parser.add_argument("--pin", type=str, default=None, help="Custom pairing PIN/secret")
    parser.add_argument("--no-watch", action="store_true", help="Start with PC clipboard watcher paused")
    parser.add_argument("--minimized", action="store_true", help="Start hidden in the system tray")
    args = parser.parse_args()

    cfg = load_client_config()
    if args.local:
        cfg = save_client_config(remote_url=None)
    elif args.connect:
        cfg = save_client_config(
            remote_url=args.connect,
            pin=args.pin,
            device_name=args.device_name,
        )

    remote_url = cfg.get("remote_url")
    pin_override = args.pin if args.pin is not None else cfg.get("pin")
    device_name = args.device_name or cfg.get("device_name")

    local_ui_port = _pick_local_port(args.local_port)
    runner = DualServerRunner(
        https_port=args.port,
        http_helper_port=args.http_port,
        local_ui_port=local_ui_port,
        use_https=not args.http,
        pin_override=pin_override,
        no_watch=args.no_watch,
        use_funnel=(not args.no_funnel) and (not remote_url),
        remote_url=remote_url,
        device_name=device_name,
    )
    runner.start()
    _wait_for_port("127.0.0.1", local_ui_port, timeout=8.0)

    bridge = DesktopBridge()
    pin_val = copypy_app.state.pin or ""
    tray_q = urlencode({"pin": pin_val, "mode": "tray"})
    win_q = urlencode({"pin": pin_val, "mode": "window"})
    tray_url = f"http://127.0.0.1:{local_ui_port}/desktop?{tray_q}"
    win_url = f"http://127.0.0.1:{local_ui_port}/desktop?{win_q}"

    # 1. Primary Tray-Locked Popup (opens directly over Copypy's tray icon)
    tray_x, tray_y = _compute_initial_logical_pos()
    tray_window = webview.create_window(
        title="Copypy",
        url=tray_url,
        js_api=bridge,
        width=TRAY_POPUP_WIDTH,
        height=TRAY_POPUP_HEIGHT,
        x=tray_x,
        y=tray_y,
        resizable=False,
        hidden=args.minimized,
        frameless=True,
        easy_drag=False,
        on_top=True,
        focus=False,
        shadow=True,
        background_color="#f5f6fa",
    )

    # 2. Optional Movable Standalone Window (opens only when user clicks Pop Out / Undock)
    main_window = webview.create_window(
        title="Copypy",
        url=win_url,
        js_api=bridge,
        width=368,
        height=580,
        min_size=(310, 440),
        resizable=True,
        hidden=True,
        background_color="#f5f6fa",
    )

    drag_monitor = TrayDragMonitor(tray_window)
    drag_monitor._visible = not args.minimized
    bridge._main_window = main_window
    bridge._drag_monitor = drag_monitor
    bridge._runner = runner

    is_quitting = False
    tray_icon: Optional[NativeWinFormsTray] = None
    receive_hud = ReceiveIndicatorHUD()

    def _quit_app() -> None:
        nonlocal is_quitting
        is_quitting = True
        copypy_app.state.on_remote_clip_received = None
        drag_monitor.stop()
        receive_hud.dispose()
        if tray_icon is not None:
            tray_icon.dispose()
        try:
            tray_window.destroy()
        except Exception:
            pass
        try:
            main_window.destroy()
        except Exception:
            pass

    def _send_dropped_files(paths: list[str]) -> None:
        """Handle files dropped directly onto Copypy's tray icon sensor."""
        drag_monitor.disarm_sensor()
        rect = drag_monitor._get_effective_icon_rect()
        anchor = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2) if rect else None
        drag_monitor.show_popup(by_drag=True, anchor_phys=anchor)
        drag_monitor.notify_drop_received()

        def _upload() -> None:
            import urllib.request

            for path_str in paths:
                p = Path(path_str)
                temp_zip: Optional[Path] = None
                try:
                    if p.is_dir():
                        # Auto-compress dropped folders into <foldername>.zip!
                        copypy_app.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
                        temp_zip = copypy_app.UPLOADS_DIR / f"dir-{int(time.time() * 1000)}-{_safe_filename(p.name, 'folder')}.zip"
                        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                            for child in p.rglob("*"):
                                if child.is_file():
                                    zf.write(child, arcname=child.relative_to(p.parent))
                        upload_path = temp_zip
                        upload_name = f"{p.name}.zip"
                    elif p.is_file():
                        upload_path = p
                        upload_name = p.name
                    else:
                        continue

                    size = upload_path.stat().st_size
                    if size > copypy_app.MAX_FILE_BYTES:
                        continue
                    suffix = upload_path.suffix.lower()
                    mime = "application/zip" if suffix == ".zip" else (mimetypes.guess_type(upload_name)[0] or "application/octet-stream")
                    is_pdf = suffix == ".pdf"
                    is_img = suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".heif"}
                    params = {"pin": pin_val, "device": "PC Tray", "filename": upload_name}
                    if not is_pdf and not is_img:
                        params["as_file"] = "true"
                    url = f"http://127.0.0.1:{local_ui_port}/api/push?{urlencode(params)}"
                    with upload_path.open("rb") as fh:
                        req = urllib.request.Request(
                            url,
                            data=fh,
                            headers={"Content-Type": mime, "Content-Length": str(size)},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=120):
                            pass
                except Exception:
                    _log(traceback.format_exc())
                finally:
                    if temp_zip is not None:
                        temp_zip.unlink(missing_ok=True)

        threading.Thread(target=_upload, daemon=True).start()

    def _on_file_hover_ready() -> None:
        """Triggered after hovering a real dragged file over Copypy's tray icon for 0.5s."""
        drag_monitor.disarm_sensor()
        rect = drag_monitor._get_effective_icon_rect()
        anchor = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2) if rect else None
        drag_monitor.show_popup(by_drag=True, anchor_phys=anchor)

    tooltip = f"Copypy (PIN {pin_val})" if pin_val else "Copypy"
    tray_icon = NativeWinFormsTray(
        tooltip=tooltip,
        on_left_click=lambda pos=None: drag_monitor.toggle_popup(anchor_phys=pos),
        on_open_window=bridge.undock_to_window,
        on_quit=_quit_app,
        on_icon_ready=drag_monitor.set_tray_icon_id,
        on_mouse_move=drag_monitor.record_icon_cursor,
    )
    tray_icon.on_sensor_ready = drag_monitor.set_sensor_hwnd
    tray_icon.on_file_hover_ready = _on_file_hover_ready
    tray_icon.on_direct_file_drop = _send_dropped_files

    def _on_webview_started() -> None:
        if tray_icon is not None:
            tray_icon.attach_to_webview(tray_window)
            if tray_icon._form is not None:
                receive_hud.attach_to_ui_form(tray_icon._form)
                copypy_app.state.on_remote_clip_received = receive_hud.show_clip
        # Keep the tray overlay out of the Windows Taskbar (only in the System Tray)
        _hide_window_from_taskbar(tray_window)
        # Give the movable standalone window Copypy's custom icon
        _set_window_copypy_icon(main_window)
        # Re-anchor the initial popup right over Copypy's real tray icon once registered
        rect = drag_monitor._get_effective_icon_rect()
        anchor = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2) if rect else None
        drag_monitor._position_popup_physical(anchor)
        drag_monitor.start()

    def _on_main_closing() -> bool:
        if not is_quitting:
            main_window.hide()
            return False
        return True

    def _on_tray_closing() -> bool:
        if not is_quitting:
            drag_monitor.hide_popup()
            return False
        return True

    def _on_closed() -> None:
        copypy_app.state.on_remote_clip_received = None
        drag_monitor.stop()
        receive_hud.dispose()
        if tray_icon is not None:
            tray_icon.dispose()
        runner.stop()

    main_window.events.closing += _on_main_closing
    tray_window.events.closing += _on_tray_closing
    tray_window.events.closed += _on_closed

    try:
        webview.start(func=_on_webview_started, gui="edgechromium")
    except Exception:
        _log(traceback.format_exc())
    finally:
        copypy_app.state.on_remote_clip_received = None
        drag_monitor.stop()
        receive_hud.dispose()
        if tray_icon is not None:
            tray_icon.dispose()
        runner.stop()


if __name__ == "__main__":
    main()
