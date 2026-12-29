"""
Copypy — Local LAN Clipboard Sync PWA Server.
Watches the Windows PC clipboard for text and images and syncs in real time
over WebSockets to any connected iPad / phone / browser PWA.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import secrets
import shutil
import socket
import tempfile
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from urllib.parse import quote, urlencode

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

from certs import CA_CERT_PATH, CERTS_DIR, ensure_certificates, get_local_ips
from clipboard_watcher import (
    IS_WINDOWS,
    RECEIVED_FILES_DIR,
    ClipboardWatcher,
    read_windows_clipboard,
    save_received_file_safe,
    write_windows_clipboard_file,
    write_windows_clipboard_file_path,
    write_windows_clipboard_image,
    write_windows_clipboard_image_file,
    write_windows_clipboard_pdf,
    write_windows_clipboard_text,
)

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
PIN_FILE = CERTS_DIR / "pin.txt"
UPLOADS_DIR = Path(tempfile.gettempdir()) / "copypy_uploads"
MAX_HISTORY = 25
MAX_FILE_MB = int(os.environ.get("COPYPY_MAX_FILE_MB", "250"))
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024  # Default 250 MB (configurable via COPYPY_MAX_FILE_MB)
INLINE_THRESHOLD_BYTES = 4 * 1024 * 1024  # Files > 4 MB stored on disk & streamed (zero WS bloat)
MAX_PAYLOAD_BYTES = 35 * 1024 * 1024  # WebSocket frame cap (large files upload via HTTP POST /api/push)


def _clip_disk_path(clip_id: str) -> Path:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOADS_DIR / f"{clip_id}.bin"


def _delete_clip_disk_file(item: Dict[str, Any]) -> None:
    if item.get("stored_on_disk") and item.get("id"):
        try:
            _clip_disk_path(str(item["id"])).unlink(missing_ok=True)
        except Exception:
            pass


def _cleanup_orphaned_uploads() -> None:
    """Remove stale files in UPLOADS_DIR not referenced by current in-memory history."""
    if not UPLOADS_DIR.exists():
        return
    active_names = {f"{item['id']}.bin" for item in state.history if item.get("id")}
    for entry in UPLOADS_DIR.iterdir():
        try:
            if entry.is_file() and entry.name not in active_names:
                entry.unlink(missing_ok=True)
        except Exception:
            pass


def _process_disk_image_sync(path: Path, size_bytes: int) -> tuple[int, int, Optional[bytes]]:
    """Inspect image dimensions and fast-convert <=4MB uploads to PNG off the event loop."""
    with Image.open(path) as img:
        width, height = img.size
        if size_bytes <= INLINE_THRESHOLD_BYTES:
            if (img.format or "").upper() == "PNG":
                return (width, height, path.read_bytes())
            buf = io.BytesIO()
            img.convert("RGBA").save(buf, format="PNG", compress_level=1)
            return (width, height, buf.getvalue())
        return (width, height, None)


def _process_inline_image_sync(raw_bytes: bytes, is_png_header: bool) -> tuple[int, int, bytes]:
    """Inspect image dimensions and fast-convert non-PNG images to PNG off the event loop."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        width, height = img.size
        if not is_png_header and (img.format or "").upper() != "PNG":
            buf = io.BytesIO()
            img.convert("RGBA").save(buf, format="PNG", compress_level=1)
            raw_bytes = buf.getvalue()
        return (width, height, raw_bytes)


def load_or_create_pin(override: Optional[str] = None, require_strong: bool = False) -> str:
    if override is not None:
        return override.strip()
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    if PIN_FILE.exists():
        saved = PIN_FILE.read_text(encoding="utf-8").strip()
        if saved and (not require_strong or len(saved) >= 10):
            return saved
    # Strong URL-safe 16-char secret (96 bits of entropy) for public Tailscale Funnel safety
    pin = secrets.token_urlsafe(12) if require_strong else f"{secrets.randbelow(9000) + 1000}"
    PIN_FILE.write_text(pin, encoding="utf-8")
    return pin


class AuthRateLimiter:
    """In-memory per-IP brute-force protection for public Funnel endpoints."""

    def __init__(self, max_failures: int = 8, window_sec: float = 300.0, lock_sec: float = 300.0) -> None:
        self.max_failures = max_failures
        self.window_sec = window_sec
        self.lock_sec = lock_sec
        self._failures: Dict[str, List[float]] = {}
        self._locked_until: Dict[str, float] = {}

    def is_blocked(self, ip: str) -> bool:
        until = self._locked_until.get(ip, 0.0)
        now = time.monotonic()
        if until > now:
            return True
        if until:
            self._locked_until.pop(ip, None)
        return False

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_sec
        recent = [t for t in self._failures.get(ip, []) if t >= cutoff]
        recent.append(now)
        self._failures[ip] = recent
        if len(recent) >= self.max_failures:
            self._locked_until[ip] = now + self.lock_sec
            self._failures.pop(ip, None)

    def record_success(self, ip: str) -> None:
        self._failures.pop(ip, None)
        self._locked_until.pop(ip, None)


def _client_ip_from_headers(headers: Any, client: Any) -> str:
    xff = headers.get("x-forwarded-for") or ""
    if xff:
        return xff.split(",")[0].strip()
    return getattr(client, "host", None) or "unknown"


def _is_direct_localhost(request: Request) -> bool:
    if request.headers.get("tailscale-funnel-request"):
        return False
    if request.headers.get("x-forwarded-for"):
        return False
    host = getattr(request.client, "host", None)
    return host in ("127.0.0.1", "::1")


class ServerState:
    def __init__(self) -> None:
        self.pin: str = ""
        self.https_enabled: bool = True
        self.port: int = 8443
        self.http_helper_port: Optional[int] = None
        self.public_url: Optional[str] = None
        self.funnel_active: bool = False
        self.funnel_enable_url: Optional[str] = None
        # Remote hub bridge (runs alongside local LAN server in hybrid mode)
        self.remote_hub_url: Optional[str] = None
        self.remote_connected: bool = False
        self.remote_self_id: Optional[str] = None
        self.remote_devices: Optional[List[Dict[str, str]]] = None
        self.remote_forward_clip: Optional[Any] = None
        self.remote_forward_clear: Optional[Any] = None
        self.remote_ssl_context: Any = None
        self._remote_copy_seq: int = 0
        self.on_remote_clip_received: Optional[Any] = None
        self.local_server_active: bool = False
        self.known_peer_lan_url: Optional[str] = None
        self._last_local_lan_hit: float = 0.0
        self.local_ips: List[str] = get_local_ips()
        self.hostname: str = socket.gethostname()
        self.history: Deque[Dict[str, Any]] = deque(maxlen=MAX_HISTORY)
        self.clients: Dict[str, Dict[str, Any]] = {}
        self.pc_watch_enabled: bool = IS_WINDOWS
        self.pc_auto_copy_from_remote: bool = IS_WINDOWS
        self.watcher: Optional[ClipboardWatcher] = None
        self.rate_limiter = AuthRateLimiter()

    def lan_url(self) -> str:
        scheme = "https" if self.https_enabled else "http"
        host = self.local_ips[0] if self.local_ips else "localhost"
        return f"{scheme}://{host}:{self.port}"

    def local_endpoint_url(self) -> Optional[str]:
        if self.local_server_active or self.https_enabled:
            return self.lan_url()
        if self.known_peer_lan_url:
            return self.known_peer_lan_url
        return None

    def server_endpoint_url(self) -> Optional[str]:
        if self.remote_hub_url:
            return self.remote_hub_url
        if self.funnel_active and self.public_url:
            return self.public_url
        return None

    def primary_url(self) -> str:
        # Local-first by default when local LAN server is active; fallback to server/public URL
        if self.local_server_active or self.https_enabled:
            return self.lan_url()
        if self.funnel_active and self.public_url:
            return self.public_url
        return self.lan_url()

    def all_urls(self) -> List[str]:
        urls: List[str] = []
        scheme = "https" if self.https_enabled else "http"
        if self.local_server_active or self.https_enabled:
            urls.extend([f"{scheme}://{ip}:{self.port}" for ip in self.local_ips])
        if self.funnel_active and self.public_url and self.public_url not in urls:
            urls.append(self.public_url)
        if not (self.local_server_active or self.https_enabled):
            urls.extend([f"{scheme}://{ip}:{self.port}" for ip in self.local_ips if f"{scheme}://{ip}:{self.port}" not in urls])
        urls.append(f"{scheme}://localhost:{self.port}")
        return urls

    def cert_download_url(self) -> Optional[str]:
        if not self.https_enabled:
            return None
        host = self.local_ips[0] if self.local_ips else "localhost"
        if self.http_helper_port:
            return f"http://{host}:{self.http_helper_port}/cert"
        return f"https://{host}:{self.port}/cert"

    def device_list(self) -> List[Dict[str, str]]:
        local_devs = [
            {"id": cid, "name": info["name"], "platform": info["platform"]}
            for cid, info in self.clients.items()
        ]
        if self.remote_hub_url and self.remote_connected and self.remote_devices:
            merged = list(local_devs)
            seen_ids = {d["id"] for d in merged}
            if self.remote_self_id:
                seen_ids.add(self.remote_self_id)
            for dev in self.remote_devices:
                did = dev.get("id")
                if did and did not in seen_ids:
                    seen_ids.add(did)
                    merged.append(dev)
            return merged
        return local_devs

    def settings_payload(self) -> Dict[str, Any]:
        return {
            "is_windows": IS_WINDOWS,
            "pc_watch_enabled": self.pc_watch_enabled,
            "pc_auto_copy_from_remote": self.pc_auto_copy_from_remote,
        }

    def note_local_lan_activity(self, request: Request) -> None:
        """Record when a LAN device (e.g. iPad Shortcut on home Wi-Fi) talks directly to this PC."""
        if not _is_direct_localhost(request) and not request.headers.get("tailscale-funnel-request"):
            self._last_local_lan_hit = time.monotonic()

    def has_local_peer(self) -> bool:
        """True if an iPad/device is connected directly over LAN WS or recently used a local LAN shortcut."""
        for info in self.clients.values():
            if info.get("name") != "PC App":
                return True
        return bool(self._last_local_lan_hit and (time.monotonic() - self._last_local_lan_hit) < 300.0)

    def has_remote_only_peer(self) -> bool:
        """True if another device (besides this PC) is currently connected via the remote homeserver hub."""
        if not (self.remote_hub_url and self.remote_connected and self.remote_devices):
            return False
        for dev in self.remote_devices:
            if dev.get("id") and dev.get("id") != self.remote_self_id:
                return True
        return False

    def should_forward_to_hub(self) -> bool:
        """
        Keep traffic 100% local whenever a local LAN peer is active and no remote-only
        device is connected to the homeserver. Only mirror to the homeserver when a remote
        device needs it (or no local peer is active, e.g. for away-from-home 5G Shortcuts).
        """
        if not (self.remote_hub_url and self.remote_connected and self.remote_forward_clip is not None):
            return False
        if self.has_remote_only_peer():
            return True
        if self.has_local_peer():
            return False
        return True

    def server_info_payload(self) -> Dict[str, Any]:
        return {
            "primary_url": self.primary_url(),
            "local_url": self.local_endpoint_url(),
            "server_url": self.server_endpoint_url(),
            "lan_url": self.lan_url(),
            "public_url": self.public_url,
            "local_server_active": self.local_server_active or self.https_enabled,
            "local_peer_active": self.has_local_peer(),
            "remote_peer_active": self.has_remote_only_peer(),
            "hybrid_mode": bool((self.local_server_active or self.https_enabled) and self.remote_hub_url),
            "funnel_active": self.funnel_active,
            "funnel_enable_url": self.funnel_enable_url,
            "remote_hub_url": self.remote_hub_url,
            "remote_connected": self.remote_connected,
            "max_file_mb": MAX_FILE_MB,
            "urls": self.all_urls(),
            "cert_url": self.cert_download_url(),
            "https": self.https_enabled or self.funnel_active,
            "pin_required": bool(self.pin),
            "pin": self.pin,
            "hostname": self.hostname,
        }

    def _append_history(self, item: Dict[str, Any]) -> None:
        if len(self.history) >= MAX_HISTORY:
            evicted = self.history.pop()
            _delete_clip_disk_file(evicted)
        self.history.appendleft(item)

    def clear_all_history(self) -> None:
        for item in list(self.history):
            _delete_clip_disk_file(item)
        self.history.clear()

    async def broadcast(self, message: Dict[str, Any], exclude_id: Optional[str] = None) -> None:
        raw = json.dumps(message)
        stale: List[str] = []
        for cid, info in list(self.clients.items()):
            if cid == exclude_id:
                continue
            ws: WebSocket = info["ws"]
            try:
                await ws.send_text(raw)
            except Exception:
                stale.append(cid)
        for cid in stale:
            self.clients.pop(cid, None)

    async def add_and_broadcast_clip(
        self,
        kind: str,
        content: str,
        source: str,
        from_pc_watcher: bool = False,
        sender_id: Optional[str] = None,
        filename: Optional[str] = None,
        mime_type: Optional[str] = None,
        disk_path: Optional[Path] = None,
        clip_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clip_id = (clip_id or "").strip()[:24] or uuid.uuid4().hex[:12]
        width: Optional[int] = None
        height: Optional[int] = None
        size_bytes = len(content.encode("utf-8"))
        clean_filename = (filename or "").strip()[:120] or None
        clean_mime = (mime_type or "").strip()[:100] or None
        stored_on_disk = False
        final_disk_path: Optional[Path] = None

        if disk_path is not None and disk_path.is_file():
            # Large file already streamed to disk (zero base64 / zero RAM spike!)
            size_bytes = disk_path.stat().st_size
            if kind == "pdf":
                clean_mime = "application/pdf"
                if not clean_filename:
                    clean_filename = "document.pdf"
                elif not clean_filename.lower().endswith(".pdf"):
                    clean_filename += ".pdf"
            elif kind == "image":
                try:
                    width, height, png_bytes = await asyncio.to_thread(
                        _process_disk_image_sync, disk_path, size_bytes
                    )
                    if png_bytes is not None:
                        size_bytes = len(png_bytes)
                        clean_mime = "image/png"
                        if size_bytes > INLINE_THRESHOLD_BYTES:
                            final_disk_path = _clip_disk_path(clip_id)
                            await asyncio.to_thread(final_disk_path.write_bytes, png_bytes)
                            stored_on_disk = True
                            content = ""
                        else:
                            content = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
                        disk_path.unlink(missing_ok=True)
                        disk_path = None
                    else:
                        clean_mime = clean_mime or "image/png"
                except Exception:
                    clean_mime = clean_mime or "application/octet-stream"
                    kind = "file"
            else:
                clean_mime = clean_mime or "application/octet-stream"
                clean_filename = clean_filename or "file.bin"

            if disk_path is not None and disk_path.is_file():
                final_disk_path = _clip_disk_path(clip_id)
                shutil.move(str(disk_path), str(final_disk_path))
                stored_on_disk = True
                content = ""
        elif kind == "image":
            # Normalize any uploaded image (JPEG/WebP/HEIC-converted) to PNG data URL
            # because Safari's ClipboardItem API works most reliably with image/png.
            if "," in content:
                header, b64_part = content.split(",", 1)
            else:
                header, b64_part = "data:image/png;base64", content
            raw_bytes = base64.b64decode(b64_part)
            width, height, raw_bytes = await asyncio.to_thread(
                _process_inline_image_sync, raw_bytes, "image/png" in header
            )
            size_bytes = len(raw_bytes)
            clean_mime = "image/png"
            if size_bytes > INLINE_THRESHOLD_BYTES:
                final_disk_path = _clip_disk_path(clip_id)
                await asyncio.to_thread(final_disk_path.write_bytes, raw_bytes)
                stored_on_disk = True
                content = ""
            else:
                content = "data:image/png;base64," + base64.b64encode(raw_bytes).decode("ascii")
        elif kind == "pdf":
            if "," in content:
                _, b64_part = content.split(",", 1)
            else:
                b64_part = content
            raw_bytes = base64.b64decode(b64_part)
            size_bytes = len(raw_bytes)
            if not clean_filename:
                clean_filename = "document.pdf"
            elif not clean_filename.lower().endswith(".pdf"):
                clean_filename += ".pdf"
            clean_mime = "application/pdf"
            if size_bytes > INLINE_THRESHOLD_BYTES:
                final_disk_path = _clip_disk_path(clip_id)
                final_disk_path.write_bytes(raw_bytes)
                stored_on_disk = True
                content = ""
            else:
                content = "data:application/pdf;base64," + base64.b64encode(raw_bytes).decode("ascii")
        elif kind == "file":
            if "," in content:
                header, b64_part = content.split(",", 1)
                if not clean_mime and header.startswith("data:") and ";" in header:
                    clean_mime = header[5 : header.index(";")] or "application/octet-stream"
            else:
                b64_part = content
            raw_bytes = base64.b64decode(b64_part)
            size_bytes = len(raw_bytes)
            clean_mime = clean_mime or "application/octet-stream"
            clean_filename = clean_filename or "file.bin"
            if size_bytes > INLINE_THRESHOLD_BYTES:
                final_disk_path = _clip_disk_path(clip_id)
                final_disk_path.write_bytes(raw_bytes)
                stored_on_disk = True
                content = ""
            else:
                content = f"data:{clean_mime};base64," + base64.b64encode(raw_bytes).decode("ascii")

        item: Dict[str, Any] = {
            "id": clip_id,
            "kind": kind,
            "content": content,
            "stored_on_disk": stored_on_disk,
            "source": source,
            "filename": clean_filename,
            "mime_type": clean_mime,
            "timestamp": int(time.time() * 1000),
            "size_bytes": size_bytes,
            "width": width,
            "height": height,
            "from_pc": from_pc_watcher,
        }

        # Always store locally & broadcast locally IMMEDIATELY (local-first: zero latency & works when server is down!)
        self._append_history(item)

        # If clip came from a remote device (or browser drop), copy it to the Windows PC clipboard
        if not from_pc_watcher and self.pc_auto_copy_from_remote and IS_WINDOWS:
            self._write_to_windows_clipboard(kind, content, clean_filename, final_disk_path, clip_id=clip_id)

        if not from_pc_watcher and source not in ("PC App", "PC Tray"):
            status = "copied" if (self.pc_auto_copy_from_remote and IS_WINDOWS) else "received"
            self._notify_remote_clip(item, status=status)

        await self.broadcast({"type": "clip", "item": item, "sender_id": sender_id})

        # Send 100% locally whenever a local LAN peer is active and no remote-only device is on the hub.
        # Only mirror to the remote homeserver when needed for remote/5G fallback devices!
        if self.should_forward_to_hub():
            async def _bg_forward() -> None:
                try:
                    await self.remote_forward_clip(
                        kind=kind,
                        content=content,
                        source=source,
                        filename=clean_filename,
                        mime_type=clean_mime,
                        disk_path=final_disk_path,
                        clip_id=clip_id,
                    )
                except Exception:
                    pass

            asyncio.create_task(_bg_forward())

        return item

    def _notify_remote_clip(self, item: Dict[str, Any], status: str = "copied") -> None:
        cb = self.on_remote_clip_received
        if cb is None:
            return
        try:
            cb(dict(item), status)
        except Exception:
            pass

    def _write_to_windows_clipboard(
        self,
        kind: str,
        content: str,
        clean_filename: Optional[str] = None,
        disk_path: Optional[Path] = None,
        clip_id: Optional[str] = None,
    ) -> None:
        if not IS_WINDOWS:
            return
        try:
            h = None
            if disk_path is not None and disk_path.is_file():
                fallback = (
                    "document.pdf"
                    if kind == "pdf"
                    else ("image.png" if kind == "image" else "file.bin")
                )
                target = save_received_file_safe(
                    src_path=disk_path,
                    filename=clean_filename,
                    fallback=fallback,
                    clip_id=clip_id,
                )
                if kind == "image":
                    h = write_windows_clipboard_image_file(target)
                else:
                    h = write_windows_clipboard_file_path(target)
            elif kind == "text":
                h = write_windows_clipboard_text(content)
            elif kind == "image" and content:
                h = write_windows_clipboard_image(content)
            elif kind == "pdf" and content:
                h = write_windows_clipboard_pdf(content, clean_filename, clip_id=clip_id)
            elif kind == "file" and content:
                h = write_windows_clipboard_file(content, clean_filename, clip_id=clip_id)
            if self.watcher is not None and h:
                self.watcher.mark_self_write(h)
        except Exception as exc:
            print(f"[Copypy] Failed to write to Windows clipboard: {exc}")

    def _download_and_copy_remote_file(self, item: Dict[str, Any], my_seq: int) -> None:
        """Stream-download a disk-backed clip from the remote homeserver and put the actual file on the Windows clipboard."""
        import urllib.request

        clip_id = str(item.get("id") or "")
        if not clip_id or not self.remote_hub_url:
            return
        kind = str(item.get("kind") or "file")
        filename = item.get("filename")
        fallback = (
            "document.pdf"
            if kind == "pdf"
            else ("image.png" if kind == "image" else "file.bin")
        )
        url = f"{self.remote_hub_url}/api/clip/{clip_id}?{urlencode({'pin': self.pin})}"
        tmp_part = _clip_disk_path(f"dl-{clip_id}-{uuid.uuid4().hex[:6]}")
        try:
            with urllib.request.urlopen(url, timeout=180, context=self.remote_ssl_context) as resp:
                with tmp_part.open("wb") as out:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
            # Cache locally on disk so Open/Save/Drag/Copy in desktop app are instant too
            cached_disk = _clip_disk_path(clip_id)
            try:
                shutil.move(str(tmp_part), str(cached_disk))
            except Exception:
                shutil.copyfile(tmp_part, cached_disk)
                tmp_part.unlink(missing_ok=True)
            # Only overwrite the Windows clipboard if no newer clip arrived while downloading
            if self._remote_copy_seq != my_seq:
                return
            self._write_to_windows_clipboard(
                kind=kind,
                content="",
                clean_filename=filename or fallback,
                disk_path=cached_disk,
                clip_id=clip_id,
            )
            self._notify_remote_clip(item, status="copied")
        except Exception as exc:
            print(f"[Copypy] Failed to download & copy remote file {clip_id}: {exc}")
        finally:
            tmp_part.unlink(missing_ok=True)

    async def apply_remote_clip(self, item: Dict[str, Any], is_from_me: bool = False) -> None:
        """Apply a clip received from the remote homeserver hub onto this PC."""
        item_id = item.get("id")
        if item_id and any(existing.get("id") == item_id for existing in self.history):
            return
        self._append_history(item)
        # Broadcast to local UI immediately so the user sees the clip without waiting for large downloads
        await self.broadcast({"type": "clip", "item": item, "sender_id": None})

        if not is_from_me and IS_WINDOWS:
            if not self.pc_auto_copy_from_remote:
                self._notify_remote_clip(item, status="received")
                return
            self._remote_copy_seq += 1
            my_seq = self._remote_copy_seq
            if item.get("content"):
                await asyncio.to_thread(
                    self._write_to_windows_clipboard,
                    item.get("kind", "text"),
                    item.get("content", ""),
                    item.get("filename"),
                    None,
                    item_id,
                )
                self._notify_remote_clip(item, status="copied")
            elif (item.get("stored_on_disk") or item.get("kind") in ("pdf", "file", "image")) and self.remote_hub_url and item_id:
                if int(item.get("size_bytes") or 0) >= 2 * 1024 * 1024:
                    self._notify_remote_clip(item, status="downloading")
                asyncio.create_task(
                    asyncio.to_thread(self._download_and_copy_remote_file, dict(item), my_seq)
                )


state = ServerState()


def _check_pin(pin: Optional[str]) -> bool:
    if not state.pin:
        return True
    candidate = (pin or "").strip()
    return secrets.compare_digest(candidate, state.pin)


def _require_auth(request: Request, pin: Optional[str]) -> None:
    ip = _client_ip_from_headers(request.headers, request.client)
    if state.rate_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in 5 minutes.")
    if not _check_pin(pin):
        if pin is not None and pin.strip():
            state.rate_limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Invalid PIN/token")
    state.rate_limiter.record_success(ip)


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()

    # Silence harmless Windows ProactorEventLoop WinError 10054 noise when
    # browsers abort/close TLS sockets (e.g. during self-signed cert prompts).
    if IS_WINDOWS:
        default_handler = loop.get_exception_handler()

        def _win_exception_handler(ev_loop: asyncio.AbstractEventLoop, context: Dict[str, Any]) -> None:
            exc = context.get("exception")
            if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                return
            if default_handler is not None:
                default_handler(ev_loop, context)
            else:
                ev_loop.default_exception_handler(context)

        loop.set_exception_handler(_win_exception_handler)

    async def on_pc_clipboard_change(
        kind: str, content: str, filename: Optional[str], disk_path: Optional[Path] = None
    ) -> None:
        mime = "application/zip" if (filename and filename.lower().endswith(".zip")) else None
        await state.add_and_broadcast_clip(
            kind=kind,
            content=content,
            source=f"{state.hostname} (PC)",
            from_pc_watcher=True,
            filename=filename,
            mime_type=mime,
            disk_path=disk_path,
        )

    _cleanup_orphaned_uploads()

    watcher = ClipboardWatcher(loop=loop, on_change=on_pc_clipboard_change)
    watcher.enabled = state.pc_watch_enabled
    watcher.start()
    state.watcher = watcher
    try:
        yield
    finally:
        watcher.stop()
        state.clear_all_history()
        _cleanup_orphaned_uploads()


app = FastAPI(title="Copypy", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/desktop")
async def desktop_ui(request: Request):
    if not _is_direct_localhost(request):
        raise HTTPException(status_code=403, detail="Desktop UI is local-only")
    return FileResponse(STATIC_DIR / "desktop.html", headers={"Cache-Control": "no-cache"})


@app.get("/tray-drop")
async def tray_drop_ui(request: Request):
    if not _is_direct_localhost(request):
        raise HTTPException(status_code=403, detail="Tray drop UI is local-only")
    return FileResponse(STATIC_DIR / "tray_drop.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def manifest():
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js")
async def service_worker():
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/cert")
async def download_ca_cert():
    if not CA_CERT_PATH.exists():
        raise HTTPException(status_code=404, detail="CA certificate not generated")
    return FileResponse(
        CA_CERT_PATH,
        media_type="application/x-x509-ca-cert",
        filename="copypy-ca.crt",
    )


@app.get("/api/info")
async def get_info(request: Request, pin: Optional[str] = Query(default=None)):
    ip = _client_ip_from_headers(request.headers, request.client)
    if state.rate_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again later.")
    authorized = _check_pin(pin)
    if not authorized and pin is not None and pin.strip():
        state.rate_limiter.record_failure(ip)
    elif authorized:
        state.rate_limiter.record_success(ip)
    return JSONResponse(
        {
            "authorized": authorized,
            "pin_required": bool(state.pin),
            "https": state.https_enabled or state.funnel_active,
            "funnel_active": state.funnel_active,
            "local_server_active": state.local_server_active or state.https_enabled,
            "local_url": state.local_endpoint_url() if authorized else None,
            "server_url": state.server_endpoint_url() if authorized else None,
            "cert_url": state.cert_download_url() if authorized else None,
            "hostname": state.hostname if authorized else None,
            "primary_url": state.primary_url() if authorized else None,
            "urls": state.all_urls() if authorized else [],
            "settings": state.settings_payload() if authorized else None,
        }
    )


class SettingsUpdate(BaseModel):
    pc_watch_enabled: Optional[bool] = None
    pc_auto_copy_from_remote: Optional[bool] = None


@app.post("/api/settings")
async def update_settings(request: Request, body: SettingsUpdate, pin: Optional[str] = Query(default=None)):
    _require_auth(request, pin)
    if body.pc_watch_enabled is not None:
        state.pc_watch_enabled = bool(body.pc_watch_enabled)
        if state.watcher is not None:
            state.watcher.enabled = state.pc_watch_enabled
    if body.pc_auto_copy_from_remote is not None:
        state.pc_auto_copy_from_remote = bool(body.pc_auto_copy_from_remote)
    payload = state.settings_payload()
    await state.broadcast({"type": "settings", "settings": payload})
    return payload


@app.post("/api/push-pc-clipboard")
async def push_pc_clipboard(request: Request, pin: Optional[str] = Query(default=None)):
    _require_auth(request, pin)
    if not IS_WINDOWS:
        raise HTTPException(status_code=400, detail="PC clipboard capture is only available on Windows")
    result = read_windows_clipboard()
    if result is None:
        raise HTTPException(status_code=404, detail="PC clipboard is empty or has unsupported content")
    kind, content, content_hash, filename, disk_path = result
    if state.watcher is not None:
        state.watcher.mark_self_write(content_hash)
    mime = "application/zip" if (filename and filename.lower().endswith(".zip")) else None
    item = await state.add_and_broadcast_clip(
        kind=kind,
        content=content,
        source=f"{state.hostname} (PC)",
        from_pc_watcher=True,
        filename=filename,
        mime_type=mime,
        disk_path=disk_path,
    )
    return {"ok": True, "id": item["id"], "kind": item["kind"]}


@app.post("/api/clear")
async def clear_history(request: Request, pin: Optional[str] = Query(default=None)):
    _require_auth(request, pin)
    state.clear_all_history()
    await state.broadcast({"type": "cleared"})
    if state.remote_hub_url and state.remote_connected and state.remote_forward_clear is not None:
        asyncio.create_task(state.remote_forward_clear())
    return {"ok": True}


@app.post("/api/push-to-hub/{clip_id}")
async def push_clip_to_hub(request: Request, clip_id: str, pin: Optional[str] = Query(default=None)):
    """Force-send a specific local clip to the remote homeserver hub (bypassing local-direct skip)."""
    _require_auth(request, pin)
    if not state.remote_hub_url or state.remote_forward_clip is None:
        raise HTTPException(status_code=400, detail="No fallback homeserver hub configured")
    if not state.remote_connected:
        raise HTTPException(status_code=503, detail="Homeserver hub is currently offline")
    item = next((it for it in list(state.history) if it.get("id") == clip_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Clip not found")

    disk_path: Optional[Path] = None
    if item.get("stored_on_disk") or not item.get("content"):
        candidate = _clip_disk_path(str(clip_id))
        if candidate.is_file():
            disk_path = candidate

    ok = await state.remote_forward_clip(
        kind=str(item.get("kind") or "text"),
        content=str(item.get("content") or ""),
        source=str(item.get("source") or f"{state.hostname} (PC)"),
        filename=item.get("filename"),
        mime_type=item.get("mime_type"),
        disk_path=disk_path,
        clip_id=str(clip_id),
    )
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to send clip to homeserver hub")
    return {"ok": True, "id": clip_id}


def _build_content_disposition(disp: str, filename: str, fallback: str) -> str:
    """Build an RFC 5987 Content-Disposition header safe for non-ASCII filenames (e.g. Hebrew)."""
    clean = filename.replace('"', "").replace("\r", "").replace("\n", "").strip()
    ascii_only = clean.encode("ascii", "ignore").decode("ascii").strip()
    if not ascii_only or ascii_only.startswith("."):
        ascii_only = fallback
    utf8_quoted = quote(clean or fallback, safe="")
    return f'{disp}; filename="{ascii_only}"; filename*=UTF-8\'\'{utf8_quoted}'


def _clip_to_http_response(item: Dict[str, Any], download: bool = False) -> Response:
    if item["kind"] == "text":
        return PlainTextResponse(
            content=item["content"],
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    disp = "attachment" if download else "inline"
    if item["kind"] == "pdf":
        fallback = f"copypy-{item.get('id', 'doc')}.pdf"
        media_type = "application/pdf"
    elif item["kind"] == "file":
        fallback = f"copypy-{item.get('id', 'file')}.bin"
        media_type = item.get("mime_type") or "application/octet-stream"
    else:
        fallback = f"copypy-{item.get('id', 'img')}.png"
        media_type = item.get("mime_type") or "image/png"

    fname = item.get("filename") or fallback
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": _build_content_disposition(disp, fname, fallback),
    }

    # Disk-backed large file: stream directly from disk (or redirect to remote hub in client mode)
    if item.get("stored_on_disk") or not item.get("content"):
        disk_file = _clip_disk_path(str(item.get("id", "")))
        if disk_file.is_file():
            return FileResponse(path=disk_file, media_type=media_type, headers=headers)
        if state.remote_hub_url and item.get("id"):
            params = {"pin": state.pin}
            if download:
                params["download"] = "true"
            remote_target = f"{state.remote_hub_url}/api/clip/{item['id']}?{urlencode(params)}"
            return RedirectResponse(url=remote_target, status_code=302)
        raise HTTPException(status_code=404, detail="Stored file not found")

    content = item["content"]
    b64_part = content.split(",", 1)[1] if "," in content else content
    raw_bytes = base64.b64decode(b64_part)
    return Response(content=raw_bytes, media_type=media_type, headers=headers)


@app.get("/api/latest")
async def get_latest_clip(request: Request, pin: Optional[str] = Query(default=None)):
    """
    Returns the latest synced clip directly as text/plain, image/png, or application/pdf.
    Designed for Apple Shortcuts: 'Get Contents of URL' -> 'Copy to Clipboard'.
    """
    _require_auth(request, pin)
    state.note_local_lan_activity(request)

    item = state.history[0] if state.history else None

    # Fallback: if history is empty on a fresh start, read current Windows clipboard live
    if item is None and IS_WINDOWS:
        result = read_windows_clipboard()
        if result is not None:
            kind, content, _, filename, disk_path = result
            mime = "application/zip" if (filename and filename.lower().endswith(".zip")) else None
            if disk_path is not None and disk_path.is_file():
                item = await state.add_and_broadcast_clip(
                    kind=kind,
                    content=content,
                    source=f"{state.hostname} (PC)",
                    from_pc_watcher=True,
                    filename=filename,
                    mime_type=mime,
                    disk_path=disk_path,
                )
            else:
                item = {"id": "live", "kind": kind, "content": content, "filename": filename, "mime_type": mime}

    if item is None:
        raise HTTPException(status_code=404, detail="No clipboard item available yet")

    return _clip_to_http_response(item)


@app.get("/api/clip/{clip_id}")
async def get_clip_file(
    request: Request,
    clip_id: str,
    pin: Optional[str] = Query(default=None),
    download: bool = Query(default=False),
):
    """Serve a specific synced clip as a raw HTTP file (ideal for opening/saving PDFs on iPadOS)."""
    _require_auth(request, pin)
    for item in state.history:
        if item["id"] == clip_id:
            return _clip_to_http_response(item, download=download)
    raise HTTPException(status_code=404, detail="Clip not found")


@app.post("/api/push")
async def push_from_shortcut(
    request: Request,
    pin: Optional[str] = Query(default=None),
    device: str = Query(default="iPad Shortcut"),
    filename: Optional[str] = Query(default=None),
    as_file: bool = Query(default=False),
    sender_id: Optional[str] = Query(default=None),
    clip_id: Optional[str] = Query(default=None),
):
    """
    Receive raw text, image, PDF, or any file (up to MAX_FILE_MB, default 250 MB)
    via streaming HTTP POST (used by Apple Shortcuts, PWA drag-drop, and PC clients).
    """
    _require_auth(request, pin)
    state.note_local_lan_activity(request)

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = UPLOADS_DIR / f"tmp-{uuid.uuid4().hex[:12]}.bin"
    total_bytes = 0
    head = bytearray()

    try:
        with tmp_path.open("wb") as f:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_FILE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File too large (max {MAX_FILE_MB} MB)",
                    )
                if len(head) < 32:
                    head.extend(chunk[: 32 - len(head)])
                f.write(chunk)
    except HTTPException:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    if total_bytes == 0:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Empty request body")

    content_type = (request.headers.get("content-type") or "").lower()
    clean_device = device.strip()[:40] or "iPad Shortcut"
    head_bytes = bytes(head)

    try:
        # 1. PDF detection (magic bytes or Content-Type)
        if head_bytes.startswith(b"%PDF-") or "application/pdf" in content_type or (
            filename and filename.lower().endswith(".pdf")
        ):
            item = await state.add_and_broadcast_clip(
                kind="pdf",
                content="",
                source=clean_device,
                from_pc_watcher=False,
                sender_id=sender_id,
                filename=filename or "document.pdf",
                mime_type="application/pdf",
                disk_path=tmp_path,
                clip_id=clip_id,
            )
            return {"ok": True, "id": item["id"], "kind": "pdf", "size_bytes": item["size_bytes"]}

        # 1b. ZIP archive detection (only treat PK magic bytes as .zip if filename isn't another archive/Office format)
        has_other_ext = bool(filename and "." in filename and not filename.lower().endswith(".zip"))
        if not has_other_ext and (
            head_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06"))
            or "application/zip" in content_type
            or "application/x-zip" in content_type
            or (filename and filename.lower().endswith(".zip"))
        ):
            zip_name = filename or "archive.zip"
            if not zip_name.lower().endswith(".zip"):
                zip_name += ".zip"
            item = await state.add_and_broadcast_clip(
                kind="file",
                content="",
                source=clean_device,
                from_pc_watcher=False,
                sender_id=sender_id,
                filename=zip_name,
                mime_type="application/zip",
                disk_path=tmp_path,
                clip_id=clip_id,
            )
            return {"ok": True, "id": item["id"], "kind": "file", "size_bytes": item["size_bytes"]}

        # 2. General binary/file upload (explicit as_file or > 4 MB non-image)
        if as_file:
            mime = content_type.split(";", 1)[0].strip() or "application/octet-stream"
            item = await state.add_and_broadcast_clip(
                kind="file",
                content="",
                source=clean_device,
                from_pc_watcher=False,
                sender_id=sender_id,
                filename=filename or "file.bin",
                mime_type=mime,
                disk_path=tmp_path,
                clip_id=clip_id,
            )
            return {"ok": True, "id": item["id"], "kind": "file", "size_bytes": item["size_bytes"]}

        # 3. Image detection (Content-Type or Pillow format sniff, including HEIC/HEIF from iPadOS)
        is_image = "image/" in content_type
        if not is_image:
            try:
                with Image.open(tmp_path) as img:
                    img.verify()
                is_image = True
            except Exception:
                is_image = False

        if is_image:
            item = await state.add_and_broadcast_clip(
                kind="image",
                content="",
                source=clean_device,
                from_pc_watcher=False,
                sender_id=sender_id,
                filename=filename,
                mime_type=content_type.split(";", 1)[0].strip() or "image/png",
                disk_path=tmp_path,
                clip_id=clip_id,
            )
            return {"ok": True, "id": item["id"], "kind": item["kind"], "size_bytes": item["size_bytes"]}

        # 4. Large non-image/non-PDF payload -> store as general file instead of decoding as text
        if total_bytes > INLINE_THRESHOLD_BYTES:
            mime = content_type.split(";", 1)[0].strip() or "application/octet-stream"
            item = await state.add_and_broadcast_clip(
                kind="file",
                content="",
                source=clean_device,
                from_pc_watcher=False,
                sender_id=sender_id,
                filename=filename or "file.bin",
                mime_type=mime,
                disk_path=tmp_path,
                clip_id=clip_id,
            )
            return {"ok": True, "id": item["id"], "kind": "file", "size_bytes": item["size_bytes"]}

        # 5. Small text or JSON body
        raw = tmp_path.read_bytes()
        tmp_path.unlink(missing_ok=True)
        text_value: Optional[str] = None
        if "application/json" in content_type:
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    candidate = parsed.get("text") or parsed.get("content")
                    if isinstance(candidate, str):
                        text_value = candidate
            except Exception:
                pass
        if text_value is None:
            text_value = raw.decode("utf-8", errors="replace")
        if not text_value:
            raise HTTPException(status_code=400, detail="No text content found")

        item = await state.add_and_broadcast_clip(
            kind="text",
            content=text_value,
            source=clean_device,
            from_pc_watcher=False,
            sender_id=sender_id,
            clip_id=clip_id,
        )
        return {"ok": True, "id": item["id"], "kind": "text", "size_bytes": item["size_bytes"]}
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    pin: Optional[str] = Query(default=None),
    device: str = Query(default="Browser"),
    platform: str = Query(default="unknown"),
    lan_url: Optional[str] = Query(default=None),
):
    await websocket.accept()
    ip = _client_ip_from_headers(websocket.headers, websocket.client)
    if state.rate_limiter.is_blocked(ip):
        await websocket.send_text(json.dumps({"type": "error", "message": "Too many failed attempts"}))
        await websocket.close(code=4003, reason="Rate limited")
        return
    if not _check_pin(pin):
        if pin is not None and pin.strip():
            state.rate_limiter.record_failure(ip)
        await websocket.send_text(json.dumps({"type": "auth_required"}))
        await websocket.close(code=4001, reason="Invalid PIN")
        return
    state.rate_limiter.record_success(ip)

    if lan_url and (lan_url.startswith("https://") or lan_url.startswith("http://")):
        clean_lan = lan_url.strip().rstrip("/")[:120]
        if state.known_peer_lan_url != clean_lan:
            state.known_peer_lan_url = clean_lan
            await state.broadcast({"type": "server_info", "server_info": state.server_info_payload()})

    client_id = uuid.uuid4().hex[:10]
    state.clients[client_id] = {
        "ws": websocket,
        "name": device[:40],
        "platform": platform[:20],
    }

    try:
        await websocket.send_text(
            json.dumps(
                {
                    "type": "init",
                    "client_id": client_id,
                    "history": list(state.history),
                    "devices": state.device_list(),
                    "settings": state.settings_payload(),
                    "server_info": state.server_info_payload(),
                }
            )
        )
        await state.broadcast({"type": "devices", "devices": state.device_list()}, exclude_id=client_id)
        await state.broadcast({"type": "server_info", "server_info": state.server_info_payload()}, exclude_id=client_id)

        while True:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > MAX_PAYLOAD_BYTES:
                await websocket.send_text(json.dumps({"type": "error", "message": "Payload too large (max 20 MB)"}))
                continue

            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "ts": int(time.time() * 1000)}))
            elif msg_type == "clip":
                kind = msg.get("kind")
                content = msg.get("content")
                source = msg.get("source") or state.clients[client_id]["name"]
                filename = msg.get("filename")
                mime_type = msg.get("mime_type")
                clip_id = msg.get("clip_id")
                if kind in ("text", "image", "pdf", "file") and isinstance(content, str) and content:
                    await state.add_and_broadcast_clip(
                        kind=kind,
                        content=content,
                        source=str(source)[:40],
                        from_pc_watcher=False,
                        sender_id=client_id,
                        filename=str(filename)[:120] if filename else None,
                        mime_type=str(mime_type)[:100] if mime_type else None,
                        clip_id=str(clip_id)[:24] if clip_id else None,
                    )
            elif msg_type == "rename":
                new_name = str(msg.get("name") or "").strip()[:40]
                if new_name:
                    state.clients[client_id]["name"] = new_name
                    await state.broadcast({"type": "devices", "devices": state.device_list()})
    except WebSocketDisconnect:
        pass
    finally:
        state.clients.pop(client_id, None)
        await state.broadcast({"type": "devices", "devices": state.device_list()})
        await state.broadcast({"type": "server_info", "server_info": state.server_info_payload()})


def _start_http_cert_helper(http_port: int, https_port: int) -> Optional[HTTPServer]:
    """
    Lightweight HTTP companion server that serves /cert (so iPadOS can download
    the local Root CA without an HTTPS warning) and redirects everything else to HTTPS.
    """

    class HelperHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep console clean

        def do_GET(self) -> None:
            if self.path.startswith("/cert") and CA_CERT_PATH.exists():
                data = CA_CERT_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-x509-ca-cert")
                self.send_header("Content-Disposition", 'attachment; filename="copypy-ca.crt"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            host = self.headers.get("Host", "").split(":")[0] or (
                state.local_ips[0] if state.local_ips else "localhost"
            )
            target = f"https://{host}:{https_port}{self.path}"
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()

    try:
        server = HTTPServer(("0.0.0.0", http_port), HelperHandler)
    except OSError:
        return None

    thread = threading.Thread(target=server.serve_forever, name="HttpCertHelper", daemon=True)
    thread.start()
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Copypy — Clipboard Sync PWA Server")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Bind host (default: 0.0.0.0; use 127.0.0.1 behind Tailscale Funnel)")
    parser.add_argument("--port", type=int, default=8443, help="Server port (default: 8443; use 8787 with --http --funnel)")
    parser.add_argument("--http-port", type=int, default=8000, help="HTTP cert-download/redirect helper port (default: 8000)")
    parser.add_argument("--http", action="store_true", help="Run plain HTTP (ideal behind Tailscale Funnel / reverse proxy)")
    parser.add_argument("--funnel", action="store_true", help="Auto-detect/configure Tailscale Funnel and enforce a strong pairing key")
    parser.add_argument("--public-url", type=str, default=None, help="Public HTTPS URL (e.g. https://homeserver.tail6524f4.ts.net)")
    parser.add_argument("--pin", type=str, default=None, help="Set a custom pairing key/PIN (use '' to disable)")
    parser.add_argument("--no-watch", action="store_true", help="Disable automatic Windows PC clipboard watching on startup")
    args = parser.parse_args()

    state.https_enabled = not args.http
    state.port = args.port
    state.pin = load_or_create_pin(args.pin, require_strong=bool(args.funnel or args.public_url))
    state.pc_watch_enabled = IS_WINDOWS and (not args.no_watch)

    if args.public_url:
        state.public_url = args.public_url.rstrip("/")
        state.funnel_active = True
    elif args.funnel:
        from tunnel import ensure_tailscale_funnel

        fst = ensure_tailscale_funnel(args.port, auto_start_tailscale=False)
        state.public_url = fst.public_url
        state.funnel_active = fst.funnel_active
        state.funnel_enable_url = fst.enable_url

    ssl_certfile: Optional[str] = None
    ssl_keyfile: Optional[str] = None
    helper_server: Optional[HTTPServer] = None

    if state.https_enabled:
        cert_path, key_path, _, local_ips = ensure_certificates()
        state.local_ips = local_ips
        ssl_certfile = str(cert_path)
        ssl_keyfile = str(key_path)
        helper_server = _start_http_cert_helper(args.http_port, args.port)
        if helper_server is not None:
            state.http_helper_port = args.http_port
    else:
        state.local_ips = get_local_ips()

    primary_url = state.primary_url()
    pair_url = f"{primary_url}/?pin={state.pin}" if state.pin else primary_url

    print("\n" + "=" * 62)
    print("  Copypy — PC <-> iPad Clipboard Sync Hub")
    print("=" * 62)
    print(f"  Bind:          {'https' if state.https_enabled else 'http'}://{args.host}:{state.port}")
    print(f"  iPad URL:      {pair_url}")
    if state.pin:
        print(f"  Pairing Key:   {state.pin}")
    if state.https_enabled and state.cert_download_url():
        print(f"  iPad Cert URL: {state.cert_download_url()}")
    print(f"  PC Auto-Watch: {'ON' if state.pc_watch_enabled else 'OFF'}")
    print("=" * 62 + "\n")

    try:
        uvicorn.run(
            app,
            host=args.host,
            port=state.port,
            ssl_certfile=ssl_certfile,
            ssl_keyfile=ssl_keyfile,
            ws_max_size=MAX_PAYLOAD_BYTES,
            log_level="warning",
        )
    finally:
        if helper_server is not None:
            helper_server.shutdown()


if __name__ == "__main__":
    main()
