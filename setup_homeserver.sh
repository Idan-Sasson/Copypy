#!/usr/bin/env bash
set -euo pipefail

# Copypy Homeserver Setup Script (Linux + Tailscale Funnel)
# Runs Copypy headless on 127.0.0.1:8787 behind Tailscale Funnel (HTTPS :443)
# and installs a systemd service so it starts automatically on boot.

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${COPYPY_PORT:-8787}"
CUSTOM_PIN="${COPYPY_PIN:-}"
SERVICE_USER="${SUDO_USER:-$USER}"

echo "=== Copypy Homeserver Setup ==="
echo "Directory: $APP_DIR"
echo "Port:      127.0.0.1:$PORT"

# 1. Create Python virtual environment and install Linux server dependencies
if [ ! -d "$APP_DIR/.venv" ]; then
  python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --upgrade pip >/dev/null
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/server_requirements.txt"

# 2. Ensure a strong secret key exists in certs/pin.txt
mkdir -p "$APP_DIR/certs"
if [ -n "$CUSTOM_PIN" ]; then
  printf "%s" "$CUSTOM_PIN" > "$APP_DIR/certs/pin.txt"
elif [ ! -f "$APP_DIR/certs/pin.txt" ] || [ "$(wc -c < "$APP_DIR/certs/pin.txt")" -lt 10 ]; then
  "$APP_DIR/.venv/bin/python" -c "import secrets; print(secrets.token_urlsafe(12), end='')" > "$APP_DIR/certs/pin.txt"
fi
PIN="$(cat "$APP_DIR/certs/pin.txt")"

# 3. Enable Tailscale Funnel on port 8787
if command -v tailscale >/dev/null 2>&1; then
  echo "Configuring Tailscale Funnel -> 127.0.0.1:$PORT ..."
  sudo tailscale funnel --bg "$PORT" || tailscale funnel --bg "$PORT" || true
  PUBLIC_DNS="$(tailscale status --json | "$APP_DIR/.venv/bin/python" -c "import json,sys; print((json.load(sys.stdin).get('Self',{}).get('DNSName') or '').rstrip('.'))" || true)"
else
  echo "WARNING: tailscale not found in PATH. Install Tailscale and run: tailscale funnel --bg $PORT"
  PUBLIC_DNS=""
fi

PUBLIC_URL=""
if [ -n "$PUBLIC_DNS" ]; then
  PUBLIC_URL="https://$PUBLIC_DNS"
fi

# 4. Install & start systemd service
EXEC_ARGS="$APP_DIR/app.py --http --host 127.0.0.1 --port $PORT --no-watch --funnel"
if [ -n "$PUBLIC_URL" ]; then
  EXEC_ARGS="$EXEC_ARGS --public-url $PUBLIC_URL"
fi

SERVICE_FILE="/etc/systemd/system/copypy.service"
sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Copypy Clipboard Sync Hub
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python $EXEC_ARGS
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now copypy.service

echo ""
echo "=============================================================="
echo "  Copypy Homeserver is running!"
echo "=============================================================="
if [ -n "$PUBLIC_URL" ]; then
  echo "  Hub URL:       $PUBLIC_URL"
  echo "  iPad PWA URL:  $PUBLIC_URL/?pin=$PIN"
  echo "  GET Shortcut:  $PUBLIC_URL/api/latest?pin=$PIN"
  echo "  POST Shortcut: $PUBLIC_URL/api/push?pin=$PIN"
fi
echo "  Pairing Key:   $PIN"
echo "=============================================================="
echo "  On each Windows PC, point Copypy to this hub:"
if [ -n "$PUBLIC_URL" ]; then
  echo "    python desktop_app.py --connect $PUBLIC_URL --pin $PIN"
fi
echo ""
