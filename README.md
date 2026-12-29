# Copypy - PC <-> iPad Clipboard Sync

A fast, compact clipboard sync app for **Windows PCs** and **iPad / iPhone** (PWA + Apple Shortcuts) supporting **text, images, PDFs, and any file** (up to 250 MB by default, configurable via `COPYPY_MAX_FILE_MB`).

## Features

- **Compact Windows Desktop App (`desktop_app.py`)**:
  - Native frameless **System Tray popup** anchored right above Copypy's tray icon (supports both LTR and Hebrew RTL taskbars, Per-Monitor DPI v2 scaling).
  - **Pop-Out (`🗗`)** button to undock into a movable, resizable window (with Always-on-Top pin).
  - **Automatic Windows Clipboard Watcher**: `Ctrl+C`, `Win+Shift+S` screenshots, and copied image/PDF/ZIP files sync automatically, with a subtle click-through floating HUD indicator when items arrive from iPad.
  - **OLE Drag-to-Tray**: hover a dragged file over Copypy's tray icon for 0.5s (or drop directly on it) to send immediately.
  - **Native Drag-Out**: drag images, PDFs, or files out of Latest/History straight into File Explorer, Desktop, or any website.
  - **Native Save As & Double-Click Open** in your default Windows apps + **Run at Windows Startup** toggle.
- **iPad / iPhone PWA & Apple Shortcuts**:
  - **Hybrid Local-First + Server Fallback**: sends directly over local Wi-Fi by default when on the same network, and automatically switches to your Linux `homeserver` (Tailscale Funnel) when away on 5G or another network - **no VPN needed** on your iPad, iPhone, or Windows PCs.
  - Full-screen tap-to-copy for text & images, plus Open / Share / Save for PDFs and files.
  - Built-in Apple Shortcut endpoints (`GET /api/latest` and `POST /api/push`, including HEIC photo support).

## Setup on a New Windows PC (Client Mode)

```powershell
git clone https://github.com/Idan-Sasson/Copypy
cd Copypy
pip install -r requirements.txt
python desktop_app.py --connect https://<your-homeserver>.ts.net:10000 --pin <YOUR_KEY>
```

After connecting once, your hub URL and pairing key are saved in `certs/config.json`, so you can simply launch [Copypy.bat](Copypy.bat) (or enable **Run at Windows Startup** from the tray icon's right-click menu).

## Setup on a Linux Homeserver (Central Hub)

```bash
git clone https://github.com/Idan-Sasson/Copypy
cd Copypy
chmod +x setup_homeserver.sh
./setup_homeserver.sh
```

This creates a `.venv`, installs `server_requirements.txt`, enables `tailscale funnel`, and installs an auto-starting `copypy.service` systemd unit.

## Standalone Local Mode (No Homeserver)

Run `Copypy.bat` (or `python app.py`) without `--connect` to run Copypy directly on a single Windows PC over local LAN HTTPS or Tailscale Funnel.
