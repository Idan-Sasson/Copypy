"""
Windows native clipboard watcher and writer for text and images.
Uses Win32 GetClipboardSequenceNumber() for near-zero CPU polling,
ctypes for Unicode text & DIB image writing, and Pillow ImageGrab for reading images.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import io
import os
import re
import shutil
import struct
import sys
import tempfile
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Awaitable, Callable, Optional, Tuple

from PIL import Image, ImageGrab

CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
DROPEFFECT_COPY = 1

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
MAX_IMAGE_FILE_BYTES = int(os.environ.get("COPYPY_MAX_FILE_MB", "250")) * 1024 * 1024
MAX_PDF_FILE_BYTES = int(os.environ.get("COPYPY_MAX_FILE_MB", "250")) * 1024 * 1024
MAX_ZIP_FILE_BYTES = int(os.environ.get("COPYPY_MAX_FILE_MB", "250")) * 1024 * 1024
INLINE_FILE_LIMIT = 4 * 1024 * 1024
RECEIVED_FILES_DIR = Path(tempfile.gettempdir()) / "copypy_received"
STAGING_DIR = Path(tempfile.gettempdir()) / "copypy_uploads"


def _hash_file_chunks(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _stage_file_copy(path: Path) -> Path:
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    staged = STAGING_DIR / f"clip-{uuid.uuid4().hex[:12]}.bin"
    shutil.copyfile(path, staged)
    return staged

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    CF_PREFERRED_DROPEFFECT = user32.RegisterClipboardFormatW("Preferred DropEffect")

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL


def _open_clipboard_with_retry(retries: int = 8, delay: float = 0.03) -> bool:
    if not IS_WINDOWS:
        return False
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def read_windows_clipboard() -> Optional[Tuple[str, str, Optional[str], Optional[str], Optional[Path]]]:
    """
    Read the current Windows clipboard.
    Returns (kind, content, content_hash, filename, disk_path) where:
      - kind == "text": content is the UTF-8 string
      - kind == "image": content is a PNG data URL (or "" with disk_path for >4 MB)
      - kind == "pdf": content is a PDF data URL (or "" with disk_path for >4 MB)
      - kind == "file": .zip archive data URL (or "" with disk_path for >4 MB)
    Returns None if empty or unsupported.
    """
    if not IS_WINDOWS:
        return None

    # 1. Try reading an image or a copied file (image / PDF / ZIP) from Explorer
    try:
        grabbed = ImageGrab.grabclipboard()
        if isinstance(grabbed, Image.Image):
            buf = io.BytesIO()
            grabbed.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            h = hashlib.sha256(png_bytes).hexdigest()
            data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
            return ("image", data_url, h, None, None)
        elif isinstance(grabbed, list) and len(grabbed) == 1:
            path = Path(grabbed[0])
            suffix = path.suffix.lower()
            if path.is_file():
                fsize = path.stat().st_size
                if suffix in IMAGE_EXTENSIONS and fsize <= MAX_IMAGE_FILE_BYTES:
                    if fsize > INLINE_FILE_LIMIT:
                        h = _hash_file_chunks(path)
                        return ("image", "", h, path.name, _stage_file_copy(path))
                    with Image.open(path) as img:
                        buf = io.BytesIO()
                        img.convert("RGBA").save(buf, format="PNG", optimize=True)
                        png_bytes = buf.getvalue()
                    h = hashlib.sha256(png_bytes).hexdigest()
                    data_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
                    return ("image", data_url, h, path.name, None)
                elif suffix == ".pdf" and fsize <= MAX_PDF_FILE_BYTES:
                    h = _hash_file_chunks(path)
                    if fsize > INLINE_FILE_LIMIT:
                        return ("pdf", "", h, path.name, _stage_file_copy(path))
                    pdf_bytes = path.read_bytes()
                    data_url = "data:application/pdf;base64," + base64.b64encode(pdf_bytes).decode("ascii")
                    return ("pdf", data_url, h, path.name, None)
                elif suffix == ".zip" and fsize <= MAX_ZIP_FILE_BYTES:
                    h = _hash_file_chunks(path)
                    if fsize > INLINE_FILE_LIMIT:
                        return ("file", "", h, path.name, _stage_file_copy(path))
                    zip_bytes = path.read_bytes()
                    data_url = "data:application/zip;base64," + base64.b64encode(zip_bytes).decode("ascii")
                    return ("file", data_url, h, path.name, None)
    except Exception:
        pass

    # 2. Try reading Unicode text
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None

    if not _open_clipboard_with_retry():
        return None

    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            text = ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()

    if not text:
        return None

    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ("text", text, h, None, None)


def write_windows_clipboard_text(text: str) -> Optional[str]:
    """Write UTF-16LE text to the Windows clipboard. Returns SHA-256 hash on success."""
    if not IS_WINDOWS:
        return None

    encoded = (text + "\x00").encode("utf-16-le")
    if not _open_clipboard_with_retry():
        return None

    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            return None
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            return None
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(h_mem)
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            kernel32.GlobalFree(h_mem)
            return None
    finally:
        user32.CloseClipboard()

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _alloc_and_set_clipboard(fmt: int, data: bytes) -> bool:
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h_mem:
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(h_mem)
    if not user32.SetClipboardData(fmt, h_mem):
        kernel32.GlobalFree(h_mem)
        return False
    return True


def _write_rgb_image_to_clipboard(img: Image.Image) -> Optional[str]:
    """Write a PIL image to the Windows clipboard as CF_DIB and return the exact post-RGB PNG hash."""
    rgb_img = img.convert("RGB")
    # Compute hash on the RGB image (matching what ImageGrab.grabclipboard() reads back from CF_DIB)
    png_buf = io.BytesIO()
    rgb_img.save(png_buf, format="PNG", optimize=True)
    png_hash = hashlib.sha256(png_buf.getvalue()).hexdigest()

    # Windows CF_DIB is BMP minus the 14-byte BITMAPFILEHEADER
    bmp_buf = io.BytesIO()
    rgb_img.save(bmp_buf, format="BMP")
    dib_data = bmp_buf.getvalue()[14:]

    if not _open_clipboard_with_retry():
        return None

    try:
        user32.EmptyClipboard()
        if not _alloc_and_set_clipboard(CF_DIB, dib_data):
            return None
    finally:
        user32.CloseClipboard()

    return png_hash


def write_windows_clipboard_image(data_url_or_b64: str) -> Optional[str]:
    """Write an image (data URL or base64 PNG/JPEG) to the Windows clipboard as CF_DIB."""
    if not IS_WINDOWS:
        return None

    if "," in data_url_or_b64:
        b64_part = data_url_or_b64.split(",", 1)[1]
    else:
        b64_part = data_url_or_b64

    raw_bytes = base64.b64decode(b64_part)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        return _write_rgb_image_to_clipboard(img)


def write_windows_clipboard_image_file(image_path: Path) -> Optional[str]:
    """Write an image file on disk to the Windows clipboard as CF_DIB (falling back to CF_HDROP)."""
    if not IS_WINDOWS or not image_path.is_file():
        return None
    try:
        with Image.open(image_path) as img:
            return _write_rgb_image_to_clipboard(img)
    except Exception:
        return write_windows_clipboard_file_path(image_path)


def save_received_file_safe(
    src_path: Optional[Path] = None,
    raw_bytes: Optional[bytes] = None,
    filename: Optional[str] = None,
    fallback: str = "file.bin",
    clip_id: Optional[str] = None,
) -> Path:
    """
    Save/move a received file into RECEIVED_FILES_DIR with its original filename.
    If the target filename is currently locked by another Windows app (e.g. an open PDF viewer),
    automatically falls back to a unique filename so clipboard copying never fails.
    """
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (filename or fallback).strip()) or fallback
    RECEIVED_FILES_DIR.mkdir(parents=True, exist_ok=True)
    target = RECEIVED_FILES_DIR / safe_name

    def _write_to(dest: Path) -> Path:
        if src_path is not None:
            shutil.copyfile(src_path, dest)
        elif raw_bytes is not None:
            dest.write_bytes(raw_bytes)
        else:
            raise ValueError("Either src_path or raw_bytes must be provided")
        return dest

    try:
        return _write_to(target)
    except PermissionError:
        stem = target.stem or "file"
        suffix = target.suffix
        tag = (clip_id or uuid.uuid4().hex)[:6]
        alt = RECEIVED_FILES_DIR / f"{stem}-{tag}{suffix}"
        return _write_to(alt)


def write_windows_clipboard_file_path(target_path: Path) -> Optional[str]:
    """
    Put an existing file on disk onto the Windows clipboard as CF_HDROP + Preferred DropEffect (Copy)
    so Ctrl+V pastes the actual file in File Explorer, Chrome, Discord, WhatsApp, etc.
    """
    if not IS_WINDOWS or not target_path.is_file():
        return None

    resolved = target_path.resolve()
    # DROPFILES struct (20 bytes): pFiles=20, pt=(0,0), fNC=0, fWide=1
    dropfiles_header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    file_list = (str(resolved) + "\x00\x00").encode("utf-16-le")
    payload = dropfiles_header + file_list
    drop_effect = struct.pack("<I", DROPEFFECT_COPY)

    if not _open_clipboard_with_retry():
        return None

    try:
        user32.EmptyClipboard()
        if not _alloc_and_set_clipboard(CF_HDROP, payload):
            return None
        if CF_PREFERRED_DROPEFFECT:
            _alloc_and_set_clipboard(CF_PREFERRED_DROPEFFECT, drop_effect)
    finally:
        user32.CloseClipboard()

    # Return content hash (matching read_windows_clipboard) so ClipboardWatcher does not echo it back
    try:
        return _hash_file_chunks(resolved)
    except Exception:
        return hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()


def write_windows_clipboard_file(
    data_url_or_b64: str,
    filename: Optional[str] = None,
    clip_id: Optional[str] = None,
) -> Optional[str]:
    """
    Save a received file (PDF or any other file) to a temporary folder and put it on
    the Windows clipboard as CF_HDROP so the user can Ctrl+V paste the actual file into Explorer or any app.
    """
    if not IS_WINDOWS:
        return None

    if "," in data_url_or_b64:
        b64_part = data_url_or_b64.split(",", 1)[1]
    else:
        b64_part = data_url_or_b64

    file_bytes = base64.b64decode(b64_part)
    target_path = save_received_file_safe(
        raw_bytes=file_bytes,
        filename=filename,
        fallback="file.bin",
        clip_id=clip_id,
    )
    return write_windows_clipboard_file_path(target_path)


def write_windows_clipboard_pdf(
    data_url_or_b64: str,
    filename: Optional[str] = None,
    clip_id: Optional[str] = None,
) -> Optional[str]:
    """Alias for writing a PDF file to the Windows clipboard as CF_HDROP."""
    name = filename or "document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return write_windows_clipboard_file(data_url_or_b64, name, clip_id=clip_id)


class ClipboardWatcher:
    """Background daemon thread that monitors the Windows PC clipboard."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_change: Callable[[str, str, Optional[str], Optional[Path]], Awaitable[None]],
        poll_interval: float = 0.25,
    ) -> None:
        self.loop = loop
        self.on_change = on_change
        self.poll_interval = poll_interval
        self.enabled = IS_WINDOWS
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_seq: int = user32.GetClipboardSequenceNumber() if IS_WINDOWS else 0
        self._last_hash: Optional[str] = None
        self._suppress_until: float = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._last_seq = user32.GetClipboardSequenceNumber()
        self._thread = threading.Thread(target=self._run, name="ClipboardWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def mark_self_write(self, content_hash: Optional[str]) -> None:
        """Prevent echoing items that the server itself just wrote to the PC clipboard."""
        with self._lock:
            self._last_hash = content_hash
            if IS_WINDOWS:
                self._last_seq = user32.GetClipboardSequenceNumber()
            self._suppress_until = time.monotonic() + 1.0

    def _run(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(self.poll_interval)
            if not self.enabled:
                continue

            seq = user32.GetClipboardSequenceNumber()
            with self._lock:
                if seq == self._last_seq:
                    continue
                if time.monotonic() < self._suppress_until:
                    self._last_seq = seq
                    continue
                self._last_seq = seq

            # Brief pause so the source app finishes writing all clipboard formats
            time.sleep(0.08)
            result = read_windows_clipboard()
            if result is None:
                continue

            kind, content, content_hash, filename, disk_path = result
            with self._lock:
                if content_hash and content_hash == self._last_hash:
                    if disk_path is not None:
                        disk_path.unlink(missing_ok=True)
                    continue
                self._last_hash = content_hash

            asyncio.run_coroutine_threadsafe(self.on_change(kind, content, filename, disk_path), self.loop)
