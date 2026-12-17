"""
Tailscale Funnel helper for Copypy.
Exposes Copypy's local HTTP backend over a permanent, globally trusted HTTPS URL
(e.g. https://<machine>.<tailnet>.ts.net) so iPad/iPhone can connect from ANY
Wi-Fi or 5G network with NO VPN and NO custom domain.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_FUNNEL_ENABLE_URL_RE = re.compile(r"https://login\.tailscale\.com/f/funnel[^\s]+")


@dataclass
class FunnelStatus:
    installed: bool = False
    running: bool = False
    dns_name: Optional[str] = None
    public_url: Optional[str] = None
    funnel_active: bool = False
    enable_url: Optional[str] = None
    error: Optional[str] = None


def _run_ts(args: list[str], timeout: float = 6.0) -> tuple[int, str, str]:
    exe = shutil.which("tailscale")
    if not exe:
        return (-1, "", "tailscale not installed")
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout.decode("utf-8", "ignore") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
        err = (exc.stderr.decode("utf-8", "ignore") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
        return (-2, out, err)
    except Exception as exc:
        return (-3, "", str(exc))


def get_tailscale_status() -> FunnelStatus:
    status = FunnelStatus()
    if not shutil.which("tailscale"):
        return status
    status.installed = True

    rc, out, err = _run_ts(["status", "--json"], timeout=5.0)
    if rc != 0 or not out.strip():
        status.error = (err or out).strip() or "Failed to query tailscale status"
        return status

    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        status.error = "Invalid JSON from tailscale status"
        return status

    status.running = data.get("BackendState") == "Running"
    dns = (data.get("Self", {}).get("DNSName") or "").rstrip(".")
    if dns:
        status.dns_name = dns
        status.public_url = f"https://{dns}"

    if status.running:
        frc, fout, _ = _run_ts(["funnel", "status"], timeout=4.0)
        if frc == 0 and "(Funnel on)" in fout:
            status.funnel_active = True

    return status


def ensure_tailscale_funnel(local_port: int, auto_start_tailscale: bool = True) -> FunnelStatus:
    """
    Ensure Tailscale is running and Tailscale Funnel is proxying HTTPS :443 -> 127.0.0.1:<local_port>.
    Never blocks indefinitely — if Funnel hasn't been enabled on the tailnet yet, captures and returns
    the one-click enable URL in status.enable_url.
    """
    status = get_tailscale_status()
    if not status.installed:
        return status

    if not status.running and auto_start_tailscale:
        _run_ts(["up", "--timeout=8s"], timeout=10.0)
        status = get_tailscale_status()

    if not status.running:
        return status

    # Check if already proxying our exact local_port with Funnel ON
    frc, fout, _ = _run_ts(["funnel", "status"], timeout=4.0)
    target_marker = f"127.0.0.1:{local_port}"
    if frc == 0 and "(Funnel on)" in fout and (target_marker in fout or f"localhost:{local_port}" in fout):
        status.funnel_active = True
        return status

    # Configure background Funnel proxy for our fixed localhost port
    rc, out, err = _run_ts(["funnel", "--bg", str(local_port)], timeout=5.0)
    combined = f"{out}\n{err}"
    match = _FUNNEL_ENABLE_URL_RE.search(combined)
    if match:
        status.funnel_active = False
        status.enable_url = match.group(0)
        return status

    if rc == 0:
        status.funnel_active = True
        return status

    # Re-check status in case it succeeded right before timeout
    frc2, fout2, _ = _run_ts(["funnel", "status"], timeout=4.0)
    if frc2 == 0 and "(Funnel on)" in fout2:
        status.funnel_active = True
    else:
        status.error = combined.strip() or "Could not enable Tailscale Funnel"
    return status
