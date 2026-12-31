(() => {
  "use strict";

  const urlParams = new URLSearchParams(location.search);
  const appMode = urlParams.get("mode") || "window"; // "tray" | "window"

  const state = {
    pin: urlParams.get("pin") || "",
    clientId: null,
    ws: null,
    reconnectDelay: 1000,
    reconnectTimer: null,
    pingTimer: null,
    history: [],
    selectedId: null,
    devices: [],
    serverInfo: null,
    settings: {
      is_windows: true,
      pc_watch_enabled: true,
      pc_auto_copy_from_remote: true,
    },
    onTop: false,
  };

  const el = {
    statusBadge: document.getElementById("statusBadge"),
    statusText: document.getElementById("statusText"),
    themeBtn: document.getElementById("themeBtn"),
    undockBtn: document.getElementById("undockBtn"),
    pinBtn: document.getElementById("pinBtn"),
    ipadBtn: document.getElementById("ipadBtn"),
    trayBtn: document.getElementById("trayBtn"),
    ipadDrawer: document.getElementById("ipadDrawer"),
    funnelBanner: document.getElementById("funnelBanner"),
    funnelStatusLabel: document.getElementById("funnelStatusLabel"),
    enableFunnelBtn: document.getElementById("enableFunnelBtn"),
    ipadUrlLabel: document.getElementById("ipadUrlLabel"),
    pinChip: document.getElementById("pinChip"),
    ipadUrlCode: document.getElementById("ipadUrlCode"),
    getShortcutCode: document.getElementById("getShortcutCode"),
    pushShortcutCode: document.getElementById("pushShortcutCode"),
    fallbackShortcutsRow: document.getElementById("fallbackShortcutsRow"),
    getServerShortcutCode: document.getElementById("getServerShortcutCode"),
    pushServerShortcutCode: document.getElementById("pushServerShortcutCode"),
    copyGetServerShortcutBtn: document.getElementById("copyGetServerShortcutBtn"),
    copyPushServerShortcutBtn: document.getElementById("copyPushServerShortcutBtn"),
    certRow: document.getElementById("certRow"),
    certUrlCode: document.getElementById("certUrlCode"),
    copyIpadUrlBtn: document.getElementById("copyIpadUrlBtn"),
    copyGetShortcutBtn: document.getElementById("copyGetShortcutBtn"),
    copyPushShortcutBtn: document.getElementById("copyPushShortcutBtn"),
    copyCertUrlBtn: document.getElementById("copyCertUrlBtn"),
    hubStateLabel: document.getElementById("hubStateLabel"),
    hubUrlInput: document.getElementById("hubUrlInput"),
    hubPinInput: document.getElementById("hubPinInput"),
    saveHubBtn: document.getElementById("saveHubBtn"),
    devicesChips: document.getElementById("devicesChips"),
    textInput: document.getElementById("textInput"),
    sendBtn: document.getElementById("sendBtn"),
    pasteBtn: document.getElementById("pasteBtn"),
    fileInput: document.getElementById("fileInput"),
    pullPcBtn: document.getElementById("pullPcBtn"),
    latestMeta: document.getElementById("latestMeta"),
    latestBody: document.getElementById("latestBody"),
    latestCopyBtn: document.getElementById("latestCopyBtn"),
    latestOpenBtn: document.getElementById("latestOpenBtn"),
    latestSaveBtn: document.getElementById("latestSaveBtn"),
    latestHubBtn: document.getElementById("latestHubBtn"),
    historyCount: document.getElementById("historyCount"),
    historyList: document.getElementById("historyList"),
    clearBtn: document.getElementById("clearBtn"),
    watchToggleBtn: document.getElementById("watchToggleBtn"),
    remoteCopyToggleBtn: document.getElementById("remoteCopyToggleBtn"),
    folderBtn: document.getElementById("folderBtn"),
    dropOverlay: document.getElementById("dropOverlay"),
    toast: document.getElementById("toast"),
  };

  const SVG_ICONS = {
    copy: `<svg class="ico-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
    pdf: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
    zip: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>`,
    file: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`,
    text: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="14" y2="17"/></svg>`,
  };

  function applyTheme(theme) {
    const t = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = t;
    localStorage.setItem("copypy_theme", t);
    if (el.themeBtn) {
      el.themeBtn.querySelector(".ico-moon")?.classList.toggle("hidden", t === "dark");
      el.themeBtn.querySelector(".ico-sun")?.classList.toggle("hidden", t !== "dark");
    }
  }
  applyTheme(localStorage.getItem("copypy_theme") || "light");

  let toastTimer = null;
  function showToast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2200);
  }

  function formatBytes(bytes) {
    if (!bytes) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatTime(ts) {
    try {
      return new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch {
      return "";
    }
  }

  function clipFileUrl(item, download = false) {
    const params = new URLSearchParams({ pin: state.pin || "" });
    if (download) params.set("download", "true");
    return `/api/clip/${encodeURIComponent(item.id)}?${params.toString()}`;
  }

  function dataUrlToBlob(dataUrl) {
    const [header, b64] = dataUrl.split(",");
    const mimeMatch = header.match(/data:([^;]+)/);
    const mime = mimeMatch ? mimeMatch[1] : "image/png";
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return new Blob([arr], { type: mime });
  }

  async function copyText(str, label = "Copied!") {
    try {
      await navigator.clipboard.writeText(str);
      showToast(label);
    } catch {
      showToast("Copy failed");
    }
  }

  async function copyItem(item) {
    if (!item) return;
    if (window.pywebview?.api?.copy_clip) {
      const res = await window.pywebview.api.copy_clip(item.id);
      if (res?.ok) {
        const label =
          item.kind === "text"
            ? "Copied text!"
            : item.kind === "image"
            ? "Copied image!"
            : item.kind === "pdf"
            ? "Copied PDF file!"
            : "Copied file!";
        showToast(label);
      } else {
        showToast(res?.error || "Copy failed");
      }
      return;
    }
    if (item.kind === "text") {
      await copyText(item.content, "Copied text!");
      return;
    }
    if (item.kind === "image") {
      try {
        const blob = item.content
          ? dataUrlToBlob(item.content)
          : await (await fetch(clipFileUrl(item, false))).blob();
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        showToast("Copied image!");
      } catch {
        showToast("Copy failed");
      }
    }
  }

  async function saveItem(item) {
    if (!item) return;
    if (window.pywebview?.api?.save_clip) {
      const res = await window.pywebview.api.save_clip(item.id);
      if (res?.ok) {
        showToast(`Saved ${res.filename || "file"}!`);
      } else if (!res?.cancelled) {
        showToast(res?.error || "Save failed");
      }
      return;
    }
    window.open(clipFileUrl(item, true), "_blank", "noopener");
  }

  async function openItem(item) {
    if (!item) return;
    if (window.pywebview?.api?.open_clip) {
      const res = await window.pywebview.api.open_clip(item.id);
      if (!res?.ok) showToast(res?.error || "Could not open file");
      return;
    }
    window.open(clipFileUrl(item, false), "_blank", "noopener");
  }

  let isOutgoingDrag = false;

  /**
   * Attach native OS file drag-out to an image, PDF, or file element.
   * Clicking (<6px movement) works normally; dragging (>6px with left button held)
   * launches Windows native OLE DoDragDrop (CF_HDROP) so you can drop into
   * File Explorer, Desktop, websites (WhatsApp/Discord/Gmail), or any app!
   */
  function attachNativeDragOut(targetEl, item) {
    if (!targetEl || !item || item.kind === "text") return;
    targetEl.classList.add("draggable-clip");
    targetEl.title = "Drag to drop into File Explorer, a website, or any app";
    targetEl.setAttribute("draggable", "false");

    targetEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest("button, a")) return;
      const startX = e.clientX;
      const startY = e.clientY;
      let triggered = false;

      const onMove = (me) => {
        if (triggered) return;
        if ((me.buttons & 1) === 0) {
          cleanup();
          return;
        }
        const dx = me.clientX - startX;
        const dy = me.clientY - startY;
        if (dx * dx + dy * dy >= 36) {
          triggered = true;
          cleanup();
          if (window.pywebview?.api?.start_file_drag) {
            isOutgoingDrag = true;
            el.dropOverlay.classList.add("hidden");
            window.pywebview.api
              .start_file_drag(item.id, appMode)
              .catch(() => {})
              .finally(() => {
                setTimeout(() => {
                  isOutgoingDrag = false;
                }, 150);
              });
          }
        }
      };

      const cleanup = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", cleanup);
      };

      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", cleanup);
    });
  }

  function getSelectedItem() {
    if (!state.history.length) return null;
    if (state.selectedId) {
      const found = state.history.find((i) => i.id === state.selectedId);
      if (found) return found;
    }
    return state.history[0];
  }

  async function pushItemToHub(item) {
    if (!item) return;
    showToast("Sending to hub…");
    try {
      const res = await fetch(
        `/api/push-to-hub/${encodeURIComponent(item.id)}?pin=${encodeURIComponent(state.pin)}`,
        { method: "POST" }
      );
      if (res.ok) {
        showToast("Sent to homeserver hub!");
      } else {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || "Failed to send to hub");
      }
    } catch {
      showToast("Failed to send to hub");
    }
  }

  function updateHubBtnVisibility() {
    if (!el.latestHubBtn) return;
    const item = getSelectedItem();
    const canPush = !!(item && state.serverInfo?.hybrid_mode && state.serverInfo?.remote_connected);
    el.latestHubBtn.classList.toggle("hidden", !canPush);
  }

  function renderLatest() {
    const item = getSelectedItem();
    if (!item) {
      el.latestMeta.textContent = "Waiting for clipboard…";
      el.latestBody.className = "latest-body empty";
      el.latestBody.innerHTML =
        "<span>Copy anything on PC (<code>Ctrl+C</code> / <code>Win+Shift+S</code>) or drop a file anywhere here.</span>";
      el.latestCopyBtn.classList.add("hidden");
      el.latestOpenBtn.classList.add("hidden");
      el.latestSaveBtn.classList.add("hidden");
      updateHubBtnVisibility();
      return;
    }

    const meta = [item.source, formatTime(item.timestamp)];
    if (item.size_bytes) meta.push(formatBytes(item.size_bytes));
    el.latestMeta.textContent = meta.join(" · ");

    el.latestBody.className = "latest-body";
    el.latestBody.innerHTML = "";

    if (item.kind === "text") {
      const pre = document.createElement("pre");
      pre.className = "latest-text";
      pre.textContent = item.content;
      el.latestBody.appendChild(pre);
      el.latestCopyBtn.classList.remove("hidden");
      el.latestOpenBtn.classList.add("hidden");
      el.latestSaveBtn.classList.remove("hidden");
    } else if (item.kind === "image") {
      const wrap = document.createElement("div");
      wrap.className = "latest-img-wrap";
      const img = document.createElement("img");
      img.className = "latest-img";
      img.src = item.content || clipFileUrl(item, false);
      img.alt = "Clipboard image";
      img.draggable = false;
      wrap.appendChild(img);
      attachNativeDragOut(wrap, item);
      wrap.addEventListener("dblclick", () => openItem(item));
      el.latestBody.appendChild(wrap);
      el.latestCopyBtn.classList.remove("hidden");
      el.latestOpenBtn.classList.remove("hidden");
      el.latestSaveBtn.classList.remove("hidden");
    } else {
      const isZip =
        (item.filename && item.filename.toLowerCase().endsWith(".zip")) ||
        (item.mime_type && item.mime_type.includes("zip"));
      const wrap = document.createElement("div");
      wrap.className = "latest-file";
      const icon = document.createElement("div");
      const badgeKind = item.kind === "pdf" ? "pdf" : isZip ? "zip" : "file";
      icon.className = `file-badge ${badgeKind}`;
      icon.innerHTML = SVG_ICONS[badgeKind];
      const info = document.createElement("div");
      const name = document.createElement("div");
      name.className = "latest-file-name";
      name.textContent = item.filename || "file";
      const sub = document.createElement("div");
      sub.className = "latest-file-sub";
      const typeLabel = item.kind === "pdf" ? "PDF" : isZip ? "ZIP Archive" : item.mime_type || "File";
      sub.textContent = `${typeLabel} · ${formatBytes(item.size_bytes)}`;
      info.appendChild(name);
      info.appendChild(sub);
      wrap.appendChild(icon);
      wrap.appendChild(info);
      attachNativeDragOut(wrap, item);
      wrap.addEventListener("dblclick", () => openItem(item));
      el.latestBody.appendChild(wrap);

      el.latestCopyBtn.classList.remove("hidden");
      el.latestOpenBtn.classList.remove("hidden");
      el.latestSaveBtn.classList.remove("hidden");
    }
    updateHubBtnVisibility();
  }

  function renderHistory() {
    el.historyCount.textContent = String(state.history.length);
    if (!state.history.length) {
      el.historyList.innerHTML = `<div class="history-empty">No recent clips</div>`;
      return;
    }

    const active = getSelectedItem();
    el.historyList.innerHTML = "";

    for (const item of state.history) {
      const row = document.createElement("div");
      row.className = "h-row" + (active && active.id === item.id ? " active" : "");
      row.dataset.id = item.id;

      if (item.kind === "image") {
        const img = document.createElement("img");
        img.className = "h-thumb";
        img.src = item.content || clipFileUrl(item, false);
        img.draggable = false;
        row.appendChild(img);
      } else {
        const isZip =
          (item.filename && item.filename.toLowerCase().endsWith(".zip")) ||
          (item.mime_type && item.mime_type.includes("zip"));
        const icon = document.createElement("div");
        const badgeKind = item.kind === "pdf" ? "pdf" : isZip ? "zip" : item.kind === "file" ? "file" : "text";
        icon.className = `h-icon file-badge ${badgeKind}`;
        icon.innerHTML = SVG_ICONS[badgeKind];
        row.appendChild(icon);
      }

      const info = document.createElement("div");
      info.className = "h-info";
      const prev = document.createElement("div");
      prev.className = "h-preview";
      prev.textContent =
        item.kind === "text"
          ? item.content.replace(/\s+/g, " ").trim().slice(0, 80)
          : item.kind === "image"
          ? `Image (${item.width || "?"}×${item.height || "?"})`
          : item.filename || "file";
      const sub = document.createElement("div");
      sub.className = "h-sub";
      sub.textContent = `${item.source} · ${formatTime(item.timestamp)}`;
      info.appendChild(prev);
      info.appendChild(sub);
      row.appendChild(info);

      const btn = document.createElement("button");
      btn.className = "mini-btn icon-chip";
      btn.title = "Copy to clipboard";
      btn.setAttribute("aria-label", "Copy");
      btn.innerHTML = SVG_ICONS.copy;
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        copyItem(item);
      });
      row.appendChild(btn);

      row.addEventListener("click", () => {
        if (state.selectedId === item.id) return;
        state.selectedId = item.id;
        // Update active highlight in-place so the DOM row isn't destroyed mid-double-click!
        for (const r of el.historyList.querySelectorAll(".h-row")) {
          r.classList.toggle("active", r.dataset.id === item.id);
        }
        renderLatest();
      });

      row.addEventListener("dblclick", (e) => {
        if (e.target.closest("button, a")) return;
        openItem(item);
      });

      if (item.kind !== "text") {
        attachNativeDragOut(row, item);
      } else {
        row.title = "Double-click to open in default app";
      }

      el.historyList.appendChild(row);
    }
  }

  function renderStatusBadge() {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      el.statusBadge.className = "mini-status disconnected";
      el.statusText.textContent = "Reconnecting…";
      return;
    }
    const count = state.devices.length;
    const info = state.serverInfo;
    el.statusBadge.className = "mini-status connected";
    if (info && info.hybrid_mode) {
      if (info.local_peer_active && !info.remote_peer_active) {
        el.statusText.textContent = `Local Direct · ${count}`;
      } else {
        el.statusText.textContent = info.remote_connected
          ? `Local + Hub · ${count}`
          : `Local · Hub offline`;
      }
    } else if (info && info.remote_hub_url && !info.local_server_active) {
      el.statusBadge.className = info.remote_connected ? "mini-status connected" : "mini-status connecting";
      el.statusText.textContent = info.remote_connected
        ? `Hub · ${count} device${count === 1 ? "" : "s"}`
        : "Connecting to hub…";
    } else {
      el.statusText.textContent = `Local · ${count} device${count === 1 ? "" : "s"}`;
    }
  }

  function renderDevices() {
    renderStatusBadge();
    el.devicesChips.innerHTML = "";
    for (const dev of state.devices) {
      const chip = document.createElement("span");
      chip.className = "dev-chip";
      chip.textContent = dev.id === state.clientId ? `${dev.name} (PC App)` : dev.name;
      el.devicesChips.appendChild(chip);
    }
  }

  function renderSettings() {
    el.watchToggleBtn.classList.toggle("on", !!state.settings.pc_watch_enabled);
    el.remoteCopyToggleBtn.classList.toggle("on", !!state.settings.pc_auto_copy_from_remote);
  }

  function renderServerInfo() {
    if (!state.serverInfo) return;
    const {
      primary_url,
      local_url,
      server_url,
      pin,
      cert_url,
      funnel_active,
      funnel_enable_url,
      remote_hub_url,
      remote_connected,
      hybrid_mode,
    } = state.serverInfo;
    const baseUrl = local_url || primary_url;
    const pairParams = new URLSearchParams();
    if (pin) pairParams.set("pin", pin);
    if (server_url && server_url !== baseUrl) pairParams.set("server", server_url);
    const pairQ = pairParams.toString() ? `?${pairParams.toString()}` : "";
    const pinQ = pin ? `?pin=${encodeURIComponent(pin)}` : "";

    el.pinChip.textContent = pin ? `KEY ${pin}` : "No Key";
    el.ipadUrlCode.textContent = `${baseUrl}/${pairQ}`;
    el.getShortcutCode.textContent = `${baseUrl}/api/latest${pinQ}`;
    el.pushShortcutCode.textContent = `${baseUrl}/api/push${pinQ}`;

    if (el.fallbackShortcutsRow && server_url && server_url !== baseUrl) {
      el.fallbackShortcutsRow.classList.remove("hidden");
      if (el.getServerShortcutCode) el.getServerShortcutCode.textContent = `${server_url}/api/latest${pinQ}`;
      if (el.pushServerShortcutCode) el.pushServerShortcutCode.textContent = `${server_url}/api/push${pinQ}`;
    } else if (el.fallbackShortcutsRow) {
      el.fallbackShortcutsRow.classList.add("hidden");
    }

    if (hybrid_mode) {
      el.ipadUrlLabel.textContent = "⚡ iPad URL (Local default + Server fallback)";
      el.hubStateLabel.textContent = remote_connected ? "● Fallback Ready" : "○ Server Offline (using Local)";
      if (!el.hubUrlInput.matches(":focus")) el.hubUrlInput.value = remote_hub_url || "";
      if (!el.hubPinInput.matches(":focus") && pin) el.hubPinInput.value = pin;
      el.funnelBanner.classList.add("hidden");
      el.certRow.classList.toggle("hidden", !cert_url);
      if (cert_url) el.certUrlCode.textContent = cert_url;
    } else if (remote_hub_url) {
      el.ipadUrlLabel.textContent = "🏠 Homeserver URL (Any Internet)";
      el.hubStateLabel.textContent = remote_connected ? "● Connected" : "○ Connecting…";
      if (!el.hubUrlInput.matches(":focus")) el.hubUrlInput.value = remote_hub_url;
      if (!el.hubPinInput.matches(":focus") && pin) el.hubPinInput.value = pin;
      el.funnelBanner.classList.add("hidden");
      el.certRow.classList.add("hidden");
    } else if (funnel_active) {
      el.ipadUrlLabel.textContent = "🌐 iPad URL (Any Internet)";
      el.hubStateLabel.textContent = "Local only";
      el.funnelBanner.classList.add("hidden");
      el.certRow.classList.toggle("hidden", !cert_url);
      if (cert_url) el.certUrlCode.textContent = cert_url;
    } else if (funnel_enable_url) {
      el.ipadUrlLabel.textContent = "iPad URL (Local Wi-Fi)";
      el.hubStateLabel.textContent = "Local only";
      el.funnelBanner.classList.remove("hidden");
      el.funnelStatusLabel.textContent = "🌐 Enable Any-Internet Access (no VPN on iPad):";
      el.enableFunnelBtn.classList.remove("hidden");
      el.enableFunnelBtn.dataset.url = funnel_enable_url;
      el.certRow.classList.toggle("hidden", !cert_url);
      if (cert_url) el.certUrlCode.textContent = cert_url;
    } else {
      el.ipadUrlLabel.textContent = "iPad URL (Local Wi-Fi)";
      el.hubStateLabel.textContent = "Local only";
      el.funnelBanner.classList.add("hidden");
      el.certRow.classList.toggle("hidden", !cert_url);
      if (cert_url) el.certUrlCode.textContent = cert_url;
    }
    renderStatusBadge();
    updateHubBtnVisibility();
  }

  function sendClip(kind, content, filename = null, mimeType = null) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      showToast("Not connected");
      return;
    }
    state.ws.send(
      JSON.stringify({
        type: "clip",
        kind,
        content,
        filename,
        mime_type: mimeType,
        source: "PC App",
      })
    );
    showToast(
      kind === "pdf"
        ? `Sent PDF: ${filename || "document.pdf"}`
        : kind === "file"
        ? `Sent file: ${filename || "file"}`
        : kind === "image"
        ? "Sent image!"
        : "Sent text!"
    );
  }

  async function readAndSendFile(file) {
    if (!file) return;
    const maxMb = state.serverInfo?.max_file_mb || 250;
    if (file.size > maxMb * 1024 * 1024) {
      showToast(`File too large (max ${maxMb} MB)`);
      return;
    }
    const isPdf =
      file.type === "application/pdf" ||
      (file.name && file.name.toLowerCase().endsWith(".pdf"));
    const isImage =
      (file.type && file.type.startsWith("image/")) ||
      (file.name && /\.(png|jpe?g|webp|gif|bmp|heic|heif)$/i.test(file.name));

    const params = new URLSearchParams({
      pin: state.pin || "",
      device: "PC App",
      filename: file.name || (isPdf ? "document.pdf" : isImage ? "image.png" : "file.bin"),
    });
    if (!isPdf && !isImage) {
      params.set("as_file", "true");
    }

    showToast(`Sending ${file.name || "file"}…`);
    try {
      const res = await fetch(`/api/push?${params.toString()}`, {
        method: "POST",
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body: file,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || "Send failed");
        return;
      }
      showToast(`Sent ${file.name || "file"}!`);
    } catch {
      showToast("Send failed");
    }
  }

  function connect() {
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams({
      pin: state.pin,
      device: "PC App",
      platform: "windows",
    });
    const ws = new WebSocket(`${proto}//${location.host}/ws?${params.toString()}`);
    state.ws = ws;

    ws.addEventListener("open", () => {
      state.reconnectDelay = 1000;
      el.statusBadge.className = "mini-status connected";
      state.pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "ping" }));
      }, 20000);
    });

    ws.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "init") {
        state.clientId = msg.client_id;
        state.history = msg.history || [];
        state.selectedId = state.history[0]?.id || null;
        state.devices = msg.devices || [];
        state.settings = msg.settings || state.settings;
        state.serverInfo = msg.server_info || null;
        renderLatest();
        renderHistory();
        renderDevices();
        renderSettings();
        renderServerInfo();
      } else if (msg.type === "clip" && msg.item) {
        state.history.unshift(msg.item);
        if (state.history.length > 25) state.history.pop();
        state.selectedId = msg.item.id;
        renderLatest();
        renderHistory();
      } else if (msg.type === "devices") {
        state.devices = msg.devices || [];
        renderDevices();
      } else if (msg.type === "settings" && msg.settings) {
        state.settings = msg.settings;
        renderSettings();
      } else if (msg.type === "sync_state") {
        state.history = msg.history || [];
        state.selectedId = state.history[0]?.id || null;
        state.devices = msg.devices || [];
        if (msg.server_info) state.serverInfo = msg.server_info;
        renderLatest();
        renderHistory();
        renderDevices();
        renderServerInfo();
      } else if (msg.type === "server_info" && msg.server_info) {
        state.serverInfo = msg.server_info;
        renderServerInfo();
      } else if (msg.type === "cleared") {
        state.history = [];
        state.selectedId = null;
        renderLatest();
        renderHistory();
      }
    });

    ws.addEventListener("close", () => {
      clearInterval(state.pingTimer);
      el.statusBadge.className = "mini-status disconnected";
      el.statusText.textContent = "Reconnecting…";
      state.reconnectTimer = setTimeout(() => {
        state.reconnectDelay = Math.min(state.reconnectDelay * 1.5, 5000);
        connect();
      }, state.reconnectDelay);
    });
  }

  // --- Controls ---
  if (el.themeBtn) {
    el.themeBtn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      applyTheme(next);
    });
  }

  if (appMode === "tray") {
    el.undockBtn.classList.remove("hidden");
    el.pinBtn.classList.add("hidden");
    el.trayBtn.title = "Hide tray popup";
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && window.pywebview?.api?.hide_tray_popup) {
        window.pywebview.api.hide_tray_popup();
      }
    });
  }

  el.undockBtn.addEventListener("click", () => {
    if (window.pywebview?.api?.undock_to_window) {
      window.pywebview.api.undock_to_window();
    }
  });

  el.ipadBtn.addEventListener("click", () => {
    const open = el.ipadDrawer.classList.toggle("hidden") === false;
    el.ipadBtn.classList.toggle("active", open);
  });

  el.pinBtn.addEventListener("click", async () => {
    if (window.pywebview?.api?.toggle_on_top) {
      state.onTop = await window.pywebview.api.toggle_on_top();
      el.pinBtn.classList.toggle("active", state.onTop);
      showToast(state.onTop ? "Pinned always on top" : "Unpinned");
    }
  });

  el.trayBtn.addEventListener("click", () => {
    if (appMode === "tray" && window.pywebview?.api?.hide_tray_popup) {
      window.pywebview.api.hide_tray_popup();
    } else if (window.pywebview?.api?.minimize_to_tray) {
      window.pywebview.api.minimize_to_tray();
    }
  });

  el.folderBtn.addEventListener("click", () => {
    if (window.pywebview?.api?.open_received_folder) {
      window.pywebview.api.open_received_folder();
    }
  });

  el.copyIpadUrlBtn.addEventListener("click", () => copyText(el.ipadUrlCode.textContent, "iPad URL copied!"));
  el.copyGetShortcutBtn.addEventListener("click", () => copyText(el.getShortcutCode.textContent, "Local GET Shortcut URL copied!"));
  el.copyPushShortcutBtn.addEventListener("click", () => copyText(el.pushShortcutCode.textContent, "Local POST Shortcut URL copied!"));
  if (el.copyGetServerShortcutBtn) {
    el.copyGetServerShortcutBtn.addEventListener("click", () => copyText(el.getServerShortcutCode.textContent, "Fallback GET Shortcut URL copied!"));
  }
  if (el.copyPushServerShortcutBtn) {
    el.copyPushServerShortcutBtn.addEventListener("click", () => copyText(el.pushServerShortcutCode.textContent, "Fallback POST Shortcut URL copied!"));
  }
  el.copyCertUrlBtn.addEventListener("click", () => copyText(el.certUrlCode.textContent, "Cert URL copied!"));
  if (el.enableFunnelBtn) {
    el.enableFunnelBtn.addEventListener("click", () => {
      const url = el.enableFunnelBtn.dataset.url;
      if (url && window.pywebview?.api?.open_external_url) {
        window.pywebview.api.open_external_url(url);
      }
    });
  }
  if (el.saveHubBtn) {
    el.saveHubBtn.addEventListener("click", async () => {
      const url = (el.hubUrlInput.value || "").trim();
      const key = (el.hubPinInput.value || "").trim();
      if (window.pywebview?.api?.set_remote_hub) {
        const res = await window.pywebview.api.set_remote_hub(url, key);
        if (res?.ok) {
          if (key) state.pin = key;
          showToast(url ? "Saved fallback hub — connecting…" : "Switched to Local only");
        }
      }
    });
  }

  el.sendBtn.addEventListener("click", () => {
    const val = el.textInput.value;
    if (!val.trim()) return;
    sendClip("text", val);
    el.textInput.value = "";
  });

  el.textInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      el.sendBtn.click();
    }
  });

  el.pasteBtn.addEventListener("click", async () => {
    try {
      const items = await navigator.clipboard.read();
      for (const ci of items) {
        const imgType = ci.types.find((t) => t.startsWith("image/"));
        if (imgType) {
          readAndSendFile(await ci.getType(imgType));
          return;
        }
        if (ci.types.includes("text/plain")) {
          const text = await (await ci.getType("text/plain")).text();
          if (text) {
            sendClip("text", text);
            return;
          }
        }
      }
      showToast("Clipboard is empty");
    } catch {
      el.pullPcBtn.click();
    }
  });

  el.fileInput.addEventListener("change", () => {
    const file = el.fileInput.files?.[0];
    if (file) readAndSendFile(file);
    el.fileInput.value = "";
  });

  el.pullPcBtn.addEventListener("click", async () => {
    const res = await fetch(`/api/push-pc-clipboard?pin=${encodeURIComponent(state.pin)}`, { method: "POST" });
    if (res.ok) {
      showToast("Sent PC clipboard!");
    } else {
      showToast("PC clipboard is empty");
    }
  });

  el.latestCopyBtn.addEventListener("click", () => copyItem(getSelectedItem()));
  el.latestOpenBtn.addEventListener("click", () => openItem(getSelectedItem()));
  el.latestSaveBtn.addEventListener("click", () => saveItem(getSelectedItem()));
  if (el.latestHubBtn) {
    el.latestHubBtn.addEventListener("click", () => pushItemToHub(getSelectedItem()));
  }

  el.clearBtn.addEventListener("click", async () => {
    await fetch(`/api/clear?pin=${encodeURIComponent(state.pin)}`, { method: "POST" });
  });

  async function postSettings(patch) {
    await fetch(`/api/settings?pin=${encodeURIComponent(state.pin)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  }

  el.watchToggleBtn.addEventListener("click", () => {
    postSettings({ pc_watch_enabled: !state.settings.pc_watch_enabled });
  });

  el.remoteCopyToggleBtn.addEventListener("click", () => {
    postSettings({ pc_auto_copy_from_remote: !state.settings.pc_auto_copy_from_remote });
  });

  // Global paste
  document.addEventListener("paste", (e) => {
    const dt = e.clipboardData;
    if (!dt) return;
    for (const item of dt.items || []) {
      if (item.kind === "file") {
        e.preventDefault();
        const f = item.getAsFile();
        if (f) readAndSendFile(f);
        return;
      }
    }
  });

  // Full-window drag & drop for ANY file
  let dragDepth = 0;
  function hasFiles(e) {
    const types = e.dataTransfer?.types;
    return types && Array.from(types).includes("Files");
  }

  window.addEventListener("dragenter", (e) => {
    if (isOutgoingDrag || !hasFiles(e)) return;
    e.preventDefault();
    dragDepth += 1;
    el.dropOverlay.classList.remove("hidden");
  });

  window.addEventListener("dragover", (e) => {
    if (isOutgoingDrag || !hasFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
  });

  window.addEventListener("dragleave", (e) => {
    if (isOutgoingDrag || !hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) el.dropOverlay.classList.add("hidden");
  });

  window.addEventListener("drop", (e) => {
    if (isOutgoingDrag) {
      e.preventDefault();
      return;
    }
    e.preventDefault();
    dragDepth = 0;
    el.dropOverlay.classList.add("hidden");
    const files = Array.from(e.dataTransfer?.files || []);
    if (!files.length) return;
    if (appMode === "tray" && window.pywebview?.api?.notify_tray_drop) {
      window.pywebview.api.notify_tray_drop();
    }
    for (const file of files) {
      readAndSendFile(file);
    }
  });

  connect();
})();
