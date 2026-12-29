"""
Remote Hub Client Bridge for Copypy PC Desktop App.
Connects outbound via WebSocket (wss://) to a central Copypy hub (e.g. your Linux
homeserver running Tailscale Funnel) so multiple Windows PCs + iPad/iPhone stay
in sync from ANY internet connection with NO VPN on any client device.
"""

from __future__ import annotations

import asyncio
import json
import socket
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import websockets

import app as copypy_app
from certs import CERTS_DIR

CONFIG_FILE = CERTS_DIR / "config.json"


def load_client_config() -> Dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_client_config(
    remote_url: Optional[str],
    pin: Optional[str] = None,
    device_name: Optional[str] = None,
) -> Dict[str, Any]:
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_client_config()
    if remote_url:
        cfg["remote_url"] = remote_url.strip().rstrip("/")
    else:
        cfg.pop("remote_url", None)
    if pin is not None:
        cfg["pin"] = pin.strip()
        if pin.strip():
            copypy_app.PIN_FILE.write_text(pin.strip(), encoding="utf-8")
    if device_name is not None and device_name.strip():
        cfg["device_name"] = device_name.strip()[:40]
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def _http_to_ws_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if clean.startswith("https://"):
        return "wss://" + clean[len("https://") :]
    if clean.startswith("http://"):
        return "ws://" + clean[len("http://") :]
    return "wss://" + clean


class RemoteHubBridge:
    """Persistent outbound WebSocket bridge to a central Copypy homeserver hub."""

    def __init__(
        self,
        remote_url: str,
        pin: str,
        device_name: Optional[str] = None,
        ssl_context: Any = None,
        lan_url: Optional[str] = None,
    ) -> None:
        self.remote_url = remote_url.strip().rstrip("/")
        self.pin = pin.strip()
        self.device_name = (device_name or f"{socket.gethostname()} (PC)").strip()[:40]
        self.ssl_context = ssl_context
        self.lan_url = (lan_url or "").strip().rstrip("/") or None
        self._stop_event = asyncio.Event()
        self._ws: Any = None
        self._my_remote_id: Optional[str] = None
        self._send_lock = asyncio.Lock()
        self._logged_offline: bool = False

    def stop(self) -> None:
        self._stop_event.set()
        ws = self._ws
        if ws is not None:
            try:
                asyncio.create_task(ws.close())
            except Exception:
                pass

    async def forward_clip(
        self,
        kind: str,
        content: str,
        source: str,
        filename: Optional[str] = None,
        mime_type: Optional[str] = None,
        disk_path: Optional[Path] = None,
        clip_id: Optional[str] = None,
    ) -> bool:
        # For disk-backed / large files, upload raw binary via HTTP POST /api/push (zero WS bloat!)
        if disk_path is not None and disk_path.is_file():
            params: Dict[str, str] = {
                "pin": self.pin,
                "device": source or self.device_name,
            }
            if self._my_remote_id:
                params["sender_id"] = self._my_remote_id
            if clip_id:
                params["clip_id"] = clip_id
            if filename:
                params["filename"] = filename
            if kind == "file":
                params["as_file"] = "true"
            url = f"{self.remote_url}/api/push?{urlencode(params)}"
            mime = mime_type or ("application/pdf" if kind == "pdf" else "application/octet-stream")

            def _upload_file() -> bool:
                size = disk_path.stat().st_size
                with disk_path.open("rb") as fh:
                    req = urllib.request.Request(
                        url,
                        data=fh,
                        headers={
                            "Content-Type": mime,
                            "Content-Length": str(size),
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=120, context=self.ssl_context) as resp:
                        return 200 <= resp.status < 300

            try:
                return await asyncio.to_thread(_upload_file)
            except Exception as exc:
                print(f"[Copypy] Remote file upload failed: {exc}")
                return False

        ws = self._ws
        if ws is None:
            return False
        payload = json.dumps(
            {
                "type": "clip",
                "kind": kind,
                "content": content,
                "source": source or self.device_name,
                "filename": filename,
                "mime_type": mime_type,
                "clip_id": clip_id,
            }
        )
        try:
            async with self._send_lock:
                await ws.send(payload)
            return True
        except Exception:
            return False

    async def forward_clear(self) -> None:
        url = f"{self.remote_url}/api/clear?{urlencode({'pin': self.pin})}"

        def _post() -> None:
            req = urllib.request.Request(url, data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=8, context=self.ssl_context):
                pass

        try:
            await asyncio.to_thread(_post)
        except Exception:
            pass

    async def run(self) -> None:
        state = copypy_app.state
        state.remote_hub_url = self.remote_url
        state.public_url = self.remote_url
        state.funnel_active = True
        state.remote_connected = False
        state.remote_self_id = None
        state.remote_forward_clip = self.forward_clip
        state.remote_forward_clear = self.forward_clear
        state.remote_ssl_context = self.ssl_context

        ws_base = _http_to_ws_url(self.remote_url)
        ws_params: Dict[str, str] = {
            "pin": self.pin,
            "device": self.device_name,
            "platform": "windows",
        }
        if self.lan_url:
            ws_params["lan_url"] = self.lan_url
        ws_url = f"{ws_base}/ws?{urlencode(ws_params)}"

        backoff = 1.5
        while not self._stop_event.is_set():
            try:
                connect_kwargs: Dict[str, Any] = {
                    "max_size": copypy_app.MAX_PAYLOAD_BYTES,
                    "ping_interval": 20,
                    "ping_timeout": 15,
                    "open_timeout": 6,
                }
                if ws_url.startswith("wss://") and self.ssl_context is not None:
                    connect_kwargs["ssl"] = self.ssl_context

                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    backoff = 1.5
                    self._logged_offline = False
                    state.remote_connected = True
                    await state.broadcast(
                        {"type": "server_info", "server_info": state.server_info_payload()}
                    )

                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue

                        mtype = msg.get("type")
                        if mtype == "init":
                            self._my_remote_id = msg.get("client_id")
                            state.remote_self_id = self._my_remote_id
                            # Merge remote history with any local clips (never wipe local clips if hub just restarted!)
                            remote_hist = msg.get("history") or []
                            merged_by_id: Dict[str, Dict[str, Any]] = {}
                            for item in list(state.history):
                                iid = item.get("id")
                                if iid:
                                    merged_by_id[iid] = item
                            for item in remote_hist:
                                iid = item.get("id")
                                if iid and iid not in merged_by_id:
                                    merged_by_id[iid] = item
                            merged = sorted(
                                merged_by_id.values(),
                                key=lambda x: int(x.get("timestamp") or 0),
                                reverse=True,
                            )[: copypy_app.MAX_HISTORY]
                            state.history.clear()
                            for item in merged:
                                state.history.append(item)
                            state.remote_devices = msg.get("devices") or []
                            await state.broadcast(
                                {
                                    "type": "sync_state",
                                    "history": list(state.history),
                                    "devices": state.device_list(),
                                    "server_info": state.server_info_payload(),
                                }
                            )
                        elif mtype == "clip" and msg.get("item"):
                            is_from_me = bool(
                                self._my_remote_id and msg.get("sender_id") == self._my_remote_id
                            )
                            await state.apply_remote_clip(msg["item"], is_from_me=is_from_me)
                        elif mtype == "devices":
                            state.remote_devices = msg.get("devices") or []
                            await state.broadcast(
                                {"type": "devices", "devices": state.device_list()}
                            )
                            await state.broadcast(
                                {"type": "server_info", "server_info": state.server_info_payload()}
                            )
                        elif mtype == "cleared":
                            state.clear_all_history()
                            await state.broadcast({"type": "cleared"})
                        elif mtype == "auth_required":
                            print("[Copypy] Remote hub rejected pairing key (invalid PIN/secret)")
                            await asyncio.sleep(5.0)
                            break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if not self._logged_offline:
                    print(f"[Copypy] Remote hub offline ({self.remote_url}): {exc} — local mode active")
                    self._logged_offline = True
            finally:
                was_connected = state.remote_connected
                self._ws = None
                state.remote_connected = False
                state.remote_self_id = None
                state.remote_devices = None
                if was_connected:
                    await state.broadcast(
                        {
                            "type": "server_info",
                            "server_info": state.server_info_payload(),
                        }
                    )
                    await state.broadcast(
                        {"type": "devices", "devices": state.device_list()}
                    )

            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 1.5, 15.0)
