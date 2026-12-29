(() => {
  "use strict";

  // --- Platform & Device Detection ---
  function detectPlatform() {
    const ua = navigator.userAgent || "";
    const isIpad =
      /iPad/i.test(ua) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (isIpad) return { platform: "ipad", defaultName: "iPad" };
    if (/iPhone/i.test(ua)) return { platform: "iphone", defaultName: "iPhone" };
    if (/Android/i.test(ua)) return { platform: "android", defaultName: "Android" };
    if (/Win/i.test(ua)) return { platform: "windows", defaultName: "Windows Browser" };
    if (/Mac/i.test(ua)) return { platform: "mac", defaultName: "Mac" };
    return { platform: "web", defaultName: "Browser" };
  }

  const detected = detectPlatform();

  function normalizeEndpoint(raw) {
    const clean = String(raw || "").trim().replace(/\/+$/, "");
    if (!clean) return "";
    if (/^https?:\/\//i.test(clean)) return clean;
    return `https://${clean}`;
  }

  function isLocalEndpoint(urlStr) {
    try {
      const host = new URL(urlStr).hostname.toLowerCase();
      if (host === "localhost" || host === "127.0.0.1" || host.endsWith(".local")) return true;
      if (/^192\.168\./.test(host) || /^10\./.test(host) || /^172\.(1[6-9]|2\d|3[01])\./.test(host)) return true;
      return false;
    } catch {
      return false;
    }
  }

  // --- App State ---
  const state = {
    pin: "",
    clientId: null,
    ws: null,
    reconnectDelay: 1000,
    reconnectTimer: null,
    pingTimer: null,
    localProbeTimer: null,
    localUrl: normalizeEndpoint(localStorage.getItem("copypy_local_url") || ""),
    serverUrl: normalizeEndpoint(localStorage.getItem("copypy_server_url") || ""),
    activeOrigin: location.origin,
    activeMode: isLocalEndpoint(location.origin) ? "local" : "server",
    switchingEndpoint: false,
    history: [],
    selectedId: null,
    pendingTapCopyId: null,
    devices: [],
    serverInfo: null,
    settings: {
      is_windows: false,
      pc_watch_enabled: true,
      pc_auto_copy_from_remote: true,
    },
    localAutoCopy: localStorage.getItem("copypy_auto_copy") !== "false",
    deviceName: localStorage.getItem("copypy_device_name") || detected.defaultName,
    // Pre-decoded image Blobs keyed by item.id so Safari clipboard.write() runs synchronously inside tap handler
    blobCache: new Map(),
  };

  function apiUrl(path) {
    const base = state.activeOrigin || location.origin;
    return `${base}${path}`;
  }

  function wsBaseFromHttp(origin) {
    if (origin.startsWith("https://")) return "wss://" + origin.slice("https://".length);
    if (origin.startsWith("http://")) return "ws://" + origin.slice("http://".length);
    return (location.protocol === "https:" ? "wss://" : "ws://") + origin;
  }

  function activeModeLabel() {
    return state.activeMode === "local" ? "Local" : "Server";
  }

  // --- DOM Elements ---
  const el = {
    statusPill: document.getElementById("statusPill"),
    statusText: document.getElementById("statusText"),
    insecureBanner: document.getElementById("insecureBanner"),
    heroCard: document.getElementById("heroCard"),
    heroMeta: document.getElementById("heroMeta"),
    heroBody: document.getElementById("heroBody"),
    heroCopyBtn: document.getElementById("heroCopyBtn"),
    heroOpenBtn: document.getElementById("heroOpenBtn"),
    heroShareBtn: document.getElementById("heroShareBtn"),
    heroDownloadBtn: document.getElementById("heroDownloadBtn"),
    pushPcBtn: document.getElementById("pushPcBtn"),
    copyStateBadge: document.getElementById("copyStateBadge"),
    tapToCopyBar: document.getElementById("tapToCopyBar"),
    deviceNameTag: document.getElementById("deviceNameTag"),
    pasteAndSendBtn: document.getElementById("pasteAndSendBtn"),
    imageInput: document.getElementById("imageInput"),
    textInput: document.getElementById("textInput"),
    sendTextBtn: document.getElementById("sendTextBtn"),
    historyCount: document.getElementById("historyCount"),
    historyList: document.getElementById("historyList"),
    clearHistoryBtn: document.getElementById("clearHistoryBtn"),
    dropOverlay: document.getElementById("dropOverlay"),
    toast: document.getElementById("toast"),
    // Modals
    pinModal: document.getElementById("pinModal"),
    pinForm: document.getElementById("pinForm"),
    pinInput: document.getElementById("pinInput"),
    pinError: document.getElementById("pinError"),
    themeBtn: document.getElementById("themeBtn"),
    connectBtn: document.getElementById("connectBtn"),
    connectModal: document.getElementById("connectModal"),
    ipadUrlText: document.getElementById("ipadUrlText"),
    copyIpadUrlBtn: document.getElementById("copyIpadUrlBtn"),
    shortcutUrlText: document.getElementById("shortcutUrlText"),
    copyShortcutUrlBtn: document.getElementById("copyShortcutUrlBtn"),
    pushShortcutUrlText: document.getElementById("pushShortcutUrlText"),
    copyPushShortcutUrlBtn: document.getElementById("copyPushShortcutUrlBtn"),
    modalPinText: document.getElementById("modalPinText"),
    certSetupBox: document.getElementById("certSetupBox"),
    certLink: document.getElementById("certLink"),
    connectedCount: document.getElementById("connectedCount"),
    devicesList: document.getElementById("devicesList"),
    settingsBtn: document.getElementById("settingsBtn"),
    settingsModal: document.getElementById("settingsModal"),
    localAutoCopyToggle: document.getElementById("localAutoCopyToggle"),
    pcWatchRow: document.getElementById("pcWatchRow"),
    pcRemoteCopyRow: document.getElementById("pcRemoteCopyRow"),
    pcWatchToggle: document.getElementById("pcWatchToggle"),
    pcAutoCopyToggle: document.getElementById("pcAutoCopyToggle"),
    deviceNameInput: document.getElementById("deviceNameInput"),
    saveDeviceNameBtn: document.getElementById("saveDeviceNameBtn"),
    localUrlInput: document.getElementById("localUrlInput"),
    serverUrlInput: document.getElementById("serverUrlInput"),
    saveEndpointsBtn: document.getElementById("saveEndpointsBtn"),
  };

  // --- Theme ---
  function applyTheme(theme) {
    const t = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = t;
    localStorage.setItem("copypy_theme", t);
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", t === "dark" ? "#111318" : "#f5f6fa");
    if (el.themeBtn) {
      el.themeBtn.querySelector(".ico-moon")?.classList.toggle("hidden", t === "dark");
      el.themeBtn.querySelector(".ico-sun")?.classList.toggle("hidden", t !== "dark");
    }
  }
  applyTheme(localStorage.getItem("copypy_theme") || "light");

  // --- Utilities ---
  let toastTimer = null;
  function showToast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2600);
  }

  function formatBytes(bytes) {
    if (!bytes) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatTime(ts) {
    try {
      return new Date(ts).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    } catch {
      return "";
    }
  }

  function dataUrlToBlob(dataUrl) {
    const [header, b64] = dataUrl.split(",");
    const mimeMatch = header.match(/data:([^;]+)/);
    const mime = mimeMatch ? mimeMatch[1] : "image/png";
    const binary = atob(b64);
    const len = binary.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return new Blob([bytes], { type: mime });
  }

  function ensureBlobCached(item) {
    if (
      item.content &&
      (item.kind === "image" || item.kind === "pdf" || item.kind === "file") &&
      !state.blobCache.has(item.id)
    ) {
      try {
        state.blobCache.set(item.id, dataUrlToBlob(item.content));
      } catch (e) {
        console.warn("Failed to decode blob", e);
      }
    }
  }

  function itemImageSrc(item) {
    return item.content || clipFileUrl(item, false);
  }

  function clipFileUrl(item, download = false) {
    const params = new URLSearchParams({ pin: state.pin || "" });
    if (download) params.set("download", "true");
    return apiUrl(`/api/clip/${encodeURIComponent(item.id)}?${params.toString()}`);
  }

  async function shareFileItem(item) {
    if (!item || (item.kind !== "pdf" && item.kind !== "file")) return;
    ensureBlobCached(item);
    const blob = state.blobCache.get(item.id);
    const filename = item.filename || (item.kind === "pdf" ? `copypy-${item.id}.pdf` : `copypy-${item.id}.bin`);
    const mime = item.mime_type || (item.kind === "pdf" ? "application/pdf" : "application/octet-stream");
    if (blob && navigator.share && navigator.canShare) {
      try {
        const file = new File([blob], filename, { type: mime });
        if (navigator.canShare({ files: [file] })) {
          await navigator.share({ files: [file], title: filename });
          return;
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;
      }
    }
    window.open(clipFileUrl(item, item.kind !== "pdf"), "_blank", "noopener");
  }

  // --- Clipboard Write (iPadOS Safari + Desktop Compatible) ---
  function fallbackCopyText(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  /**
   * Copy an item to the local device clipboard.
   * Calls navigator.clipboard synchronously (no awaits beforehand) so iPadOS Safari
   * honors the user gesture when invoked from a tap/click event.
   */
  function copyItemToClipboard(item, { silent = false } = {}) {
    if (!item) return Promise.resolve(false);

    if (item.kind === "text") {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard
          .writeText(item.content)
          .then(() => {
            onCopySuccess(item, silent);
            return true;
          })
          .catch(() => {
            if (!silent && fallbackCopyText(item.content)) {
              onCopySuccess(item, false);
              return true;
            }
            return false;
          });
      }
      if (!silent && fallbackCopyText(item.content)) {
        onCopySuccess(item, false);
        return Promise.resolve(true);
      }
      return Promise.resolve(false);
    }

    if (item.kind === "image") {
      ensureBlobCached(item);
      const blob = state.blobCache.get(item.id);
      if (blob && navigator.clipboard && navigator.clipboard.write && typeof ClipboardItem !== "undefined") {
        try {
          const clipItem = new ClipboardItem({ "image/png": blob });
          return navigator.clipboard
            .write([clipItem])
            .then(() => {
              onCopySuccess(item, silent);
              return true;
            })
            .catch(() => false);
        } catch {
          return Promise.resolve(false);
        }
      }
      return Promise.resolve(false);
    }

    return Promise.resolve(false);
  }

  function onCopySuccess(item, wasAuto) {
    if (state.pendingTapCopyId === item.id) {
      state.pendingTapCopyId = null;
    }
    el.heroCard.classList.remove("needs-tap");
    el.tapToCopyBar.classList.add("hidden");
    el.heroCard.classList.add("copied-flash");
    setTimeout(() => el.heroCard.classList.remove("copied-flash"), 900);

    el.copyStateBadge.textContent = wasAuto ? "✓ Auto-copied" : "✓ Copied";
    el.copyStateBadge.className = "badge success";
    el.copyStateBadge.classList.remove("hidden");

    showToast(wasAuto ? "Auto-copied to clipboard!" : "Copied to clipboard!");
  }

  function markNeedsTapToCopy(item) {
    state.pendingTapCopyId = item.id;
    el.heroCard.classList.add("needs-tap");
    el.tapToCopyBar.classList.remove("hidden");
    el.copyStateBadge.textContent = "Tap to copy";
    el.copyStateBadge.className = "badge pending";
    el.copyStateBadge.classList.remove("hidden");
  }

  // --- Rendering ---
  function getSelectedItem() {
    if (!state.history.length) return null;
    if (state.selectedId) {
      const found = state.history.find((i) => i.id === state.selectedId);
      if (found) return found;
    }
    return state.history[0];
  }

  function renderHero() {
    const item = getSelectedItem();
    if (!item) {
      el.heroMeta.textContent = "Waiting for something to be copied…";
      el.heroBody.className = "hero-body empty-state";
      el.heroBody.innerHTML = `
        <div class="empty-illustration">📋</div>
        <p class="empty-title">Ready to sync</p>
        <p class="empty-sub">
          Copy text, a screenshot (<code>Win+Shift+S</code>), or a PDF file on your PC and it will appear here instantly.
        </p>
      `;
      el.heroCopyBtn.disabled = true;
      el.heroCopyBtn.classList.remove("hidden");
      el.heroOpenBtn.classList.add("hidden");
      el.heroShareBtn.classList.add("hidden");
      el.heroDownloadBtn.classList.add("hidden");
      el.copyStateBadge.classList.add("hidden");
      el.tapToCopyBar.classList.add("hidden");
      el.heroCard.classList.remove("needs-tap");
      return;
    }

    const details = [item.source, formatTime(item.timestamp)];
    if (item.kind === "image" && item.width && item.height) {
      details.push(`${item.width}×${item.height}`);
    }
    if ((item.kind === "pdf" || item.kind === "file") && item.filename) {
      details.push(item.filename);
    }
    if (item.size_bytes) {
      details.push(formatBytes(item.size_bytes));
    }
    el.heroMeta.textContent = details.join(" · ");

    el.heroBody.className = "hero-body";
    el.heroBody.innerHTML = "";

    if (item.kind === "text") {
      const pre = document.createElement("pre");
      pre.className = "hero-text";
      pre.textContent = item.content;
      el.heroBody.appendChild(pre);
      el.heroCopyBtn.classList.remove("hidden");
      el.heroCopyBtn.disabled = false;
      el.heroOpenBtn.classList.add("hidden");
      el.heroShareBtn.classList.add("hidden");
      el.heroDownloadBtn.classList.add("hidden");
    } else if (item.kind === "pdf") {
      const wrap = document.createElement("div");
      wrap.className = "hero-pdf-card";

      const icon = document.createElement("div");
      icon.className = "hero-pdf-icon";
      icon.textContent = "📄";

      const name = document.createElement("div");
      name.className = "hero-pdf-name";
      name.textContent = item.filename || "document.pdf";

      const sub = document.createElement("div");
      sub.className = "hero-pdf-sub";
      sub.textContent = `PDF Document${item.size_bytes ? " · " + formatBytes(item.size_bytes) : ""}`;

      wrap.appendChild(icon);
      wrap.appendChild(name);
      wrap.appendChild(sub);

      // Show embedded PDF preview on desktop browsers (iPad standalone PWAs handle PDFs better via Open/Share)
      if (detected.platform !== "ipad" && detected.platform !== "iphone") {
        const iframe = document.createElement("iframe");
        iframe.className = "hero-pdf-frame";
        iframe.src = clipFileUrl(item, false);
        iframe.title = item.filename || "PDF preview";
        wrap.appendChild(iframe);
      }

      el.heroBody.appendChild(wrap);

      el.heroCopyBtn.classList.add("hidden");
      el.heroOpenBtn.href = clipFileUrl(item, false);
      el.heroOpenBtn.textContent = "📄 Open PDF";
      el.heroOpenBtn.classList.remove("hidden");
      el.heroShareBtn.textContent = "📤 Share PDF";
      el.heroShareBtn.classList.remove("hidden");
      el.heroDownloadBtn.href = clipFileUrl(item, true);
      el.heroDownloadBtn.download = item.filename || `copypy-${item.id}.pdf`;
      el.heroDownloadBtn.textContent = "⬇️ Save PDF";
      el.heroDownloadBtn.classList.remove("hidden");
    } else if (item.kind === "file") {
      const isZip =
        (item.filename && item.filename.toLowerCase().endsWith(".zip")) ||
        (item.mime_type && item.mime_type.includes("zip"));
      const wrap = document.createElement("div");
      wrap.className = "hero-pdf-card";

      const icon = document.createElement("div");
      icon.className = "hero-pdf-icon";
      icon.textContent = isZip ? "🗜️" : "📎";

      const name = document.createElement("div");
      name.className = "hero-pdf-name";
      name.textContent = item.filename || (isZip ? "archive.zip" : "file");

      const sub = document.createElement("div");
      sub.className = "hero-pdf-sub";
      const typeLabel = isZip ? "ZIP Archive" : item.mime_type || "File";
      sub.textContent = `${typeLabel}${item.size_bytes ? " · " + formatBytes(item.size_bytes) : ""}`;

      wrap.appendChild(icon);
      wrap.appendChild(name);
      wrap.appendChild(sub);
      el.heroBody.appendChild(wrap);

      el.heroCopyBtn.classList.add("hidden");
      el.heroOpenBtn.classList.add("hidden");
      el.heroShareBtn.textContent = "📤 Share File";
      el.heroShareBtn.classList.remove("hidden");
      el.heroDownloadBtn.href = clipFileUrl(item, true);
      el.heroDownloadBtn.download = item.filename || `copypy-${item.id}.bin`;
      el.heroDownloadBtn.textContent = "⬇️ Save File";
      el.heroDownloadBtn.classList.remove("hidden");
    } else {
      const wrap = document.createElement("div");
      wrap.className = "hero-image-wrap";
      const img = document.createElement("img");
      img.className = "hero-image";
      img.src = itemImageSrc(item);
      img.alt = "Synced clipboard image";
      wrap.appendChild(img);
      el.heroBody.appendChild(wrap);

      el.heroCopyBtn.classList.remove("hidden");
      el.heroCopyBtn.disabled = false;
      el.heroOpenBtn.classList.add("hidden");
      el.heroShareBtn.classList.add("hidden");
      el.heroDownloadBtn.href = clipFileUrl(item, true);
      el.heroDownloadBtn.download = item.filename || `copypy-${item.id}.png`;
      el.heroDownloadBtn.textContent = "⬇️ Save Image";
      el.heroDownloadBtn.classList.remove("hidden");
    }

    if (state.pendingTapCopyId === item.id) {
      el.heroCard.classList.add("needs-tap");
      el.tapToCopyBar.classList.remove("hidden");
    } else {
      el.heroCard.classList.remove("needs-tap");
      el.tapToCopyBar.classList.add("hidden");
    }
  }

  function renderHistory() {
    el.historyCount.textContent = String(state.history.length);
    if (!state.history.length) {
      el.historyList.innerHTML = `<div class="history-empty">No clips yet.</div>`;
      return;
    }

    const activeItem = getSelectedItem();
    el.historyList.innerHTML = "";

    for (const item of state.history) {
      const row = document.createElement("div");
      row.className = "history-item" + (activeItem && activeItem.id === item.id ? " active" : "");

      if (item.kind === "image") {
        const img = document.createElement("img");
        img.className = "history-thumb";
        img.src = itemImageSrc(item);
        img.alt = "Image thumbnail";
        row.appendChild(img);
      } else {
        const isZip =
          (item.filename && item.filename.toLowerCase().endsWith(".zip")) ||
          (item.mime_type && item.mime_type.includes("zip"));
        const icon = document.createElement("div");
        icon.className = "history-icon";
        icon.textContent = item.kind === "pdf" ? "📄" : isZip ? "🗜️" : item.kind === "file" ? "📎" : "📝";
        row.appendChild(icon);
      }

      const info = document.createElement("div");
      info.className = "history-info";

      const preview = document.createElement("div");
      preview.className = "history-preview";
      preview.textContent =
        item.kind === "text"
          ? item.content.replace(/\s+/g, " ").trim().slice(0, 120)
          : item.kind === "pdf" || item.kind === "file"
          ? item.filename || "file"
          : `Image (${item.width || "?"}×${item.height || "?"})`;

      const sub = document.createElement("div");
      sub.className = "history-sub";
      sub.textContent = `${item.source} · ${formatTime(item.timestamp)}`;

      info.appendChild(preview);
      info.appendChild(sub);
      row.appendChild(info);

      const actionBtn = document.createElement("button");
      actionBtn.className = "btn btn-secondary btn-sm";
      actionBtn.textContent = item.kind === "pdf" || item.kind === "file" ? "Open" : "Copy";
      actionBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        state.selectedId = item.id;
        renderHero();
        renderHistory();
        if (item.kind === "pdf" || item.kind === "file") {
          shareFileItem(item);
        } else {
          copyItemToClipboard(item).then((ok) => {
            if (!ok) showToast("Could not copy — check HTTPS/permissions");
          });
        }
      });
      row.appendChild(actionBtn);

      row.addEventListener("click", () => {
        state.selectedId = item.id;
        renderHero();
        renderHistory();
      });

      el.historyList.appendChild(row);
    }
  }

  function renderDevices() {
    const count = state.devices.length;
    el.connectedCount.textContent = String(count);
    el.devicesList.innerHTML = "";
    if (!count) {
      el.devicesList.innerHTML = `<span class="meta-line">No devices connected</span>`;
    } else {
      for (const dev of state.devices) {
        const chip = document.createElement("span");
        chip.className = "device-chip";
        const isMe = dev.id === state.clientId;
        chip.textContent = `${dev.name}${isMe ? " (This device)" : ""}`;
        el.devicesList.appendChild(chip);
      }
    }

    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      el.statusText.textContent = `${activeModeLabel()} · ${count} device${count === 1 ? "" : "s"}`;
    }
  }

  function renderSettings() {
    el.localAutoCopyToggle.checked = state.localAutoCopy;
    el.pcWatchToggle.checked = !!state.settings.pc_watch_enabled;
    el.pcAutoCopyToggle.checked = !!state.settings.pc_auto_copy_from_remote;
    el.deviceNameTag.textContent = state.deviceName;
    el.deviceNameInput.value = state.deviceName;
    if (el.localUrlInput && !el.localUrlInput.matches(":focus")) {
      el.localUrlInput.value = state.localUrl || "";
    }
    if (el.serverUrlInput && !el.serverUrlInput.matches(":focus")) {
      el.serverUrlInput.value = state.serverUrl || "";
    }

    const isWin = !!state.settings.is_windows;
    el.pcWatchRow.classList.toggle("hidden", !isWin);
    el.pcRemoteCopyRow.classList.toggle("hidden", !isWin);
    el.pushPcBtn.classList.toggle("hidden", !isWin);
  }

  function syncEndpointsFromServerInfo(info) {
    if (!info) return;
    if (info.local_url) {
      const cleanLocal = normalizeEndpoint(info.local_url);
      if (cleanLocal && cleanLocal !== state.localUrl) {
        state.localUrl = cleanLocal;
        localStorage.setItem("copypy_local_url", cleanLocal);
      }
    }
    if (info.server_url) {
      const cleanServer = normalizeEndpoint(info.server_url);
      if (cleanServer && cleanServer !== state.serverUrl) {
        state.serverUrl = cleanServer;
        localStorage.setItem("copypy_server_url", cleanServer);
      }
    }
    renderSettings();
  }

  function renderServerInfo() {
    if (!state.serverInfo) return;
    syncEndpointsFromServerInfo(state.serverInfo);
    const { primary_url, local_url, server_url, pin, cert_url, https } = state.serverInfo;
    const baseForIpad = local_url || primary_url || state.activeOrigin;
    const pairParams = new URLSearchParams();
    if (pin) pairParams.set("pin", pin);
    if (server_url && server_url !== baseForIpad) pairParams.set("server", server_url);
    const qStr = pairParams.toString();
    const pairUrl = qStr ? `${baseForIpad}/?${qStr}` : baseForIpad;
    const activeBase = state.activeOrigin || baseForIpad;
    const shortcutUrl = pin
      ? `${activeBase}/api/latest?pin=${encodeURIComponent(pin)}`
      : `${activeBase}/api/latest`;
    const pushShortcutUrl = pin
      ? `${activeBase}/api/push?pin=${encodeURIComponent(pin)}`
      : `${activeBase}/api/push`;
    el.ipadUrlText.textContent = pairUrl;
    if (el.shortcutUrlText) el.shortcutUrlText.textContent = shortcutUrl;
    if (el.pushShortcutUrlText) el.pushShortcutUrlText.textContent = pushShortcutUrl;
    el.modalPinText.textContent = pin || "None";

    if (https && cert_url) {
      el.certSetupBox.classList.remove("hidden");
      el.certLink.href = cert_url;
      el.certLink.textContent = cert_url;
    } else {
      el.certSetupBox.classList.add("hidden");
    }
  }

  // --- Sending Clips ---
  function sendClip(kind, content, filename = null, mimeType = null) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      showToast("Not connected to server");
      return;
    }
    state.ws.send(
      JSON.stringify({
        type: "clip",
        kind,
        content,
        filename,
        mime_type: mimeType,
        source: state.deviceName,
      })
    );
    const label =
      kind === "pdf"
        ? `Copied & sent PDF: ${filename || "document.pdf"}`
        : kind === "file"
        ? `Copied & sent file: ${filename || "file"}`
        : kind === "image"
        ? "Copied & sent image!"
        : "Copied & sent text!";
    showToast(label);
  }

  async function readAndSendFile(file) {
    if (!file) return;
    const maxMb = state.serverInfo?.max_file_mb || 250;
    if (file.size > maxMb * 1024 * 1024) {
      showToast(`File is too large (max ${maxMb} MB)`);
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
      device: state.deviceName,
      filename: file.name || (isPdf ? "document.pdf" : isImage ? "image.png" : "file.bin"),
    });
    if (!isPdf && !isImage) {
      params.set("as_file", "true");
    }

    showToast(`Uploading ${file.name || "file"}…`);
    try {
      const res = await fetch(apiUrl(`/api/push?${params.toString()}`), {
        method: "POST",
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body: file,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || "Upload failed");
        return;
      }
      showToast(`Sent ${file.name || "file"}!`);
    } catch {
      showToast("Upload failed — check connection");
    }
  }

  // --- WebSocket Connection ---
  function setConnectionStatus(status, label) {
    el.statusPill.className = `status-pill ${status}`;
    el.statusText.textContent = label;
  }

  async function probeEndpoint(origin, timeoutMs = 1800) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(
        `${origin}/api/info?pin=${encodeURIComponent(state.pin || "")}`,
        { cache: "no-store", signal: controller.signal }
      );
      if (!res.ok) return { reachable: false };
      const info = await res.json();
      return { reachable: true, authorized: !!info.authorized, info };
    } catch {
      return { reachable: false };
    } finally {
      clearTimeout(timer);
    }
  }

  function getOrderedCandidates() {
    const list = [];
    const add = (url, mode) => {
      const norm = normalizeEndpoint(url);
      if (!norm) return;
      if (!list.some((c) => c.origin === norm)) {
        list.push({ origin: norm, mode });
      }
    };
    // Local PC is ALWAYS tried first; remote server is fallback
    add(state.localUrl, "local");
    add(state.serverUrl, "server");
    if (location.origin && location.origin !== "null") {
      add(location.origin, isLocalEndpoint(location.origin) ? "local" : "server");
    }
    return list;
  }

  function stopLocalReturnProbe() {
    clearInterval(state.localProbeTimer);
    state.localProbeTimer = null;
  }

  function startLocalReturnProbe() {
    stopLocalReturnProbe();
    if (state.activeMode !== "server" || !state.localUrl || state.localUrl === state.activeOrigin) {
      return;
    }
    // Periodically check if Local PC is back in range (e.g. returned to home Wi-Fi)
    state.localProbeTimer = setInterval(async () => {
      if (document.visibilityState !== "visible") return;
      if (state.activeMode !== "server" || !state.localUrl) return;
      const res = await probeEndpoint(state.localUrl, 1500);
      if (res.reachable && res.authorized) {
        stopLocalReturnProbe();
        showToast("Local PC detected — switching to Local");
        switchToEndpoint(state.localUrl, "local");
      }
    }, 25000);
  }

  function switchToEndpoint(origin, mode) {
    state.switchingEndpoint = true;
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);
    stopLocalReturnProbe();
    if (state.ws) {
      try {
        state.ws.close();
      } catch {}
      state.ws = null;
    }
    state.activeOrigin = origin;
    state.activeMode = mode;
    state.switchingEndpoint = false;
    openWebSocketToActive();
  }

  async function connectWebSocket() {
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);
    stopLocalReturnProbe();

    const candidates = getOrderedCandidates();
    const prevMode = state.activeMode;
    let chosen = null;

    for (let i = 0; i < candidates.length; i++) {
      const cand = candidates[i];
      setConnectionStatus(
        "connecting",
        cand.mode === "local" ? "Trying Local…" : i > 0 ? "Trying Server…" : "Connecting…"
      );
      const timeout = cand.mode === "local" ? 1800 : 3500;
      const probe = await probeEndpoint(cand.origin, timeout);
      if (probe.reachable) {
        if (!probe.authorized) {
          state.activeOrigin = cand.origin;
          state.activeMode = cand.mode;
          setConnectionStatus("disconnected", "PIN required");
          el.pinModal.classList.remove("hidden");
          if (state.pin) {
            el.pinError.classList.remove("hidden");
          } else {
            el.pinError.classList.add("hidden");
          }
          el.pinInput.focus();
          return;
        }
        chosen = cand;
        if (probe.info) syncEndpointsFromServerInfo(probe.info);
        break;
      }
    }

    if (!chosen) {
      setConnectionStatus("disconnected", "Reconnecting…");
      state.reconnectTimer = setTimeout(() => {
        state.reconnectDelay = Math.min(state.reconnectDelay * 1.5, 8000);
        connectWebSocket();
      }, state.reconnectDelay);
      return;
    }

    state.activeOrigin = chosen.origin;
    state.activeMode = chosen.mode;
    if (prevMode !== chosen.mode && candidates.length > 1) {
      showToast(
        chosen.mode === "local"
          ? "Connected to Local PC"
          : "Local unavailable — switched to Server"
      );
    }
    openWebSocketToActive();
  }

  function openWebSocketToActive() {
    clearTimeout(state.reconnectTimer);
    clearInterval(state.pingTimer);

    const wsBase = wsBaseFromHttp(state.activeOrigin);
    const params = new URLSearchParams({
      pin: state.pin || "",
      device: state.deviceName,
      platform: detected.platform,
    });
    const wsUrl = `${wsBase}/ws?${params.toString()}`;

    const ws = new WebSocket(wsUrl);
    state.ws = ws;
    let authRejected = false;

    ws.addEventListener("open", () => {
      state.reconnectDelay = 1000;
      setConnectionStatus("connected", `${activeModeLabel()} · Connected`);
      el.pinModal.classList.add("hidden");
      el.pinError.classList.add("hidden");

      if (state.activeMode === "server") {
        startLocalReturnProbe();
      } else {
        stopLocalReturnProbe();
      }

      state.pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping" }));
        }
      }, 20000);
    });

    ws.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }

      if (msg.type === "auth_required") {
        authRejected = true;
        setConnectionStatus("disconnected", "PIN required");
        el.pinModal.classList.remove("hidden");
        if (state.pin) {
          el.pinError.classList.remove("hidden");
        }
        el.pinInput.focus();
        return;
      }

      if (msg.type === "init") {
        state.clientId = msg.client_id;
        state.history = msg.history || [];
        state.history.forEach(ensureBlobCached);
        state.selectedId = state.history[0]?.id || null;
        state.devices = msg.devices || [];
        state.settings = msg.settings || state.settings;
        state.serverInfo = msg.server_info || null;

        renderHero();
        renderHistory();
        renderDevices();
        renderSettings();
        renderServerInfo();
      } else if (msg.type === "clip" && msg.item) {
        const item = msg.item;
        ensureBlobCached(item);
        state.history.unshift(item);
        if (state.history.length > 25) {
          const removed = state.history.pop();
          if (removed) state.blobCache.delete(removed.id);
        }
        state.selectedId = item.id;
        el.copyStateBadge.classList.add("hidden");

        const isFromMe = msg.sender_id && msg.sender_id === state.clientId;
        renderHero();
        renderHistory();

        if (!isFromMe && (item.kind === "pdf" || item.kind === "file")) {
          el.copyStateBadge.textContent = item.kind === "pdf" ? "📄 PDF ready" : "📎 File ready";
          el.copyStateBadge.className = "badge pending";
          el.copyStateBadge.classList.remove("hidden");
          showToast(`Received: ${item.filename || "file"}`);
        } else if (!isFromMe && state.localAutoCopy) {
          copyItemToClipboard(item, { silent: true }).then((ok) => {
            if (!ok) {
              // iPadOS Safari blocks async clipboard writes without a tap -> show 1-tap bar
              markNeedsTapToCopy(item);
            }
          });
        }
      } else if (msg.type === "devices") {
        state.devices = msg.devices || [];
        renderDevices();
      } else if (msg.type === "settings" && msg.settings) {
        state.settings = msg.settings;
        renderSettings();
      } else if (msg.type === "server_info" && msg.server_info) {
        state.serverInfo = msg.server_info;
        renderServerInfo();
      } else if (msg.type === "cleared") {
        state.history = [];
        state.selectedId = null;
        state.pendingTapCopyId = null;
        state.blobCache.clear();
        renderHero();
        renderHistory();
        showToast("History cleared");
      } else if (msg.type === "error" && msg.message) {
        showToast(msg.message);
      }
    });

    ws.addEventListener("close", (event) => {
      if (state.ws !== ws) return;
      clearInterval(state.pingTimer);
      stopLocalReturnProbe();
      if (state.switchingEndpoint) return;
      if (authRejected || event.code === 4001) {
        setConnectionStatus("disconnected", "PIN required");
        el.pinModal.classList.remove("hidden");
        if (state.pin) {
          el.pinError.classList.remove("hidden");
        }
        el.pinInput.focus();
        return;
      }

      setConnectionStatus("disconnected", "Reconnecting…");
      // Fail over quickly (250ms) when an alternate endpoint exists
      const hasFallback = getOrderedCandidates().length > 1;
      const delay = hasFallback && state.reconnectDelay <= 1000 ? 250 : state.reconnectDelay;
      state.reconnectTimer = setTimeout(() => {
        state.reconnectDelay = Math.min(state.reconnectDelay * 1.5, 8000);
        connectWebSocket();
      }, delay);
    });
  }

  // --- Event Listeners ---
  // Tapping anywhere on the screen when a new clip is waiting copies it immediately!
  document.addEventListener("click", (e) => {
    if (!state.pendingTapCopyId) return;
    if (e.target.closest("button, a, input, textarea, label, .modal-backdrop")) return;
    const item = getSelectedItem();
    if (!item || state.pendingTapCopyId !== item.id) return;
    copyItemToClipboard(item).then((ok) => {
      if (!ok) showToast("Copy failed — ensure HTTPS is active");
    });
  });

  el.heroCopyBtn.addEventListener("click", () => {
    const item = getSelectedItem();
    if (!item) return;
    copyItemToClipboard(item).then((ok) => {
      if (!ok) showToast("Copy failed — ensure HTTPS is active");
    });
  });

  el.heroShareBtn.addEventListener("click", () => {
    const item = getSelectedItem();
    if (item && (item.kind === "pdf" || item.kind === "file")) shareFileItem(item);
  });

  el.pushPcBtn.addEventListener("click", async () => {
    try {
      const res = await fetch(apiUrl(`/api/push-pc-clipboard?pin=${encodeURIComponent(state.pin)}`), {
        method: "POST",
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        showToast(data.detail || "PC clipboard is empty");
      }
    } catch {
      showToast("Failed to pull PC clipboard");
    }
  });

  el.sendTextBtn.addEventListener("click", () => {
    const text = el.textInput.value;
    if (!text.trim()) return;
    sendClip("text", text);
    el.textInput.value = "";
  });

  el.textInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      el.sendTextBtn.click();
    }
  });

  el.imageInput.addEventListener("change", () => {
    const file = el.imageInput.files?.[0];
    if (file) readAndSendFile(file);
    el.imageInput.value = "";
  });

  // One-tap Paste & Send (reads both images and text from clipboard)
  el.pasteAndSendBtn.addEventListener("click", async () => {
    if (navigator.clipboard && navigator.clipboard.read) {
      try {
        const items = await navigator.clipboard.read();
        for (const clipItem of items) {
          const imgType = clipItem.types.find((t) => t.startsWith("image/"));
          if (imgType) {
            const blob = await clipItem.getType(imgType);
            readAndSendFile(blob);
            return;
          }
          if (clipItem.types.includes("text/plain")) {
            const blob = await clipItem.getType("text/plain");
            const text = await blob.text();
            if (text) {
              sendClip("text", text);
              return;
            }
          }
        }
        showToast("Clipboard is empty");
        return;
      } catch {
        // Fall through to readText / manual paste prompt
      }
    }

    if (navigator.clipboard && navigator.clipboard.readText) {
      try {
        const text = await navigator.clipboard.readText();
        if (text) {
          sendClip("text", text);
          return;
        }
      } catch {
        // Fall through
      }
    }

    el.textInput.focus();
    showToast("Paste into the box (Ctrl+V / iPad Paste)");
  });

  // Global paste event (works for images AND text on both PC and iPad)
  document.addEventListener("paste", (e) => {
    if (!el.pinModal.classList.contains("hidden")) return;
    const dt = e.clipboardData;
    if (!dt) return;

    // Check for pasted image or PDF first
    for (const item of dt.items || []) {
      if (item.type && (item.type.startsWith("image/") || item.type === "application/pdf")) {
        e.preventDefault();
        const file = item.getAsFile();
        if (file) readAndSendFile(file);
        return;
      }
    }

    // If user pasted text while NOT focused inside an input/textarea, send it directly
    const tag = (document.activeElement?.tagName || "").toUpperCase();
    if (tag !== "TEXTAREA" && tag !== "INPUT") {
      const text = dt.getData("text/plain");
      if (text) {
        e.preventDefault();
        sendClip("text", text);
      }
    }
  });

  // Drag & drop ANY file anywhere on the page to immediately copy & send it
  let dragDepth = 0;

  function hasDraggedFiles(e) {
    const types = e.dataTransfer?.types;
    return types && Array.from(types).includes("Files");
  }

  window.addEventListener("dragenter", (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
    dragDepth += 1;
    el.dropOverlay?.classList.remove("hidden");
  });

  window.addEventListener("dragover", (e) => {
    if (!hasDraggedFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
  });

  window.addEventListener("dragleave", (e) => {
    if (!hasDraggedFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      el.dropOverlay?.classList.add("hidden");
    }
  });

  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    el.dropOverlay?.classList.add("hidden");
    const files = Array.from(e.dataTransfer?.files || []);
    if (!files.length) return;
    for (const file of files) {
      readAndSendFile(file);
    }
  });

  // Clear history
  el.clearHistoryBtn.addEventListener("click", async () => {
    await fetch(apiUrl(`/api/clear?pin=${encodeURIComponent(state.pin)}`), { method: "POST" });
  });

  // PIN Form
  el.pinForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const entered = el.pinInput.value.trim();
    if (!entered) return;
    state.pin = entered;
    localStorage.setItem("copypy_pin", entered);
    connectWebSocket();
  });

  // Modals & Theme
  if (el.themeBtn) {
    el.themeBtn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      applyTheme(next);
    });
  }
  el.connectBtn.addEventListener("click", () => el.connectModal.classList.remove("hidden"));
  el.settingsBtn.addEventListener("click", () => el.settingsModal.classList.remove("hidden"));

  document.querySelectorAll(".close-modal").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.close)?.classList.add("hidden");
    });
  });

  [el.connectModal, el.settingsModal].forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) backdrop.classList.add("hidden");
    });
  });

  el.copyIpadUrlBtn.addEventListener("click", () => {
    const url = el.ipadUrlText.textContent;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(() => showToast("iPad URL copied!"));
    } else if (fallbackCopyText(url)) {
      showToast("iPad URL copied!");
    }
  });

  if (el.copyShortcutUrlBtn) {
    el.copyShortcutUrlBtn.addEventListener("click", () => {
      const url = el.shortcutUrlText.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(() => showToast("PC → iPad Shortcut URL copied!"));
      } else if (fallbackCopyText(url)) {
        showToast("PC → iPad Shortcut URL copied!");
      }
    });
  }

  if (el.copyPushShortcutUrlBtn) {
    el.copyPushShortcutUrlBtn.addEventListener("click", () => {
      const url = el.pushShortcutUrlText.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(() => showToast("iPad → PC Shortcut URL copied!"));
      } else if (fallbackCopyText(url)) {
        showToast("iPad → PC Shortcut URL copied!");
      }
    });
  }

  // Settings Toggles
  el.localAutoCopyToggle.addEventListener("change", () => {
    state.localAutoCopy = el.localAutoCopyToggle.checked;
    localStorage.setItem("copypy_auto_copy", String(state.localAutoCopy));
  });

  async function postSettings(patch) {
    await fetch(apiUrl(`/api/settings?pin=${encodeURIComponent(state.pin)}`), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  }

  el.pcWatchToggle.addEventListener("change", () => {
    postSettings({ pc_watch_enabled: el.pcWatchToggle.checked });
  });

  el.pcAutoCopyToggle.addEventListener("change", () => {
    postSettings({ pc_auto_copy_from_remote: el.pcAutoCopyToggle.checked });
  });

  el.saveDeviceNameBtn.addEventListener("click", () => {
    const name = el.deviceNameInput.value.trim();
    if (!name) return;
    state.deviceName = name;
    localStorage.setItem("copypy_device_name", name);
    el.deviceNameTag.textContent = name;
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: "rename", name }));
    }
    showToast("Device name updated");
  });

  if (el.saveEndpointsBtn) {
    el.saveEndpointsBtn.addEventListener("click", () => {
      const localVal = normalizeEndpoint(el.localUrlInput?.value || "");
      const serverVal = normalizeEndpoint(el.serverUrlInput?.value || "");
      state.localUrl = localVal;
      state.serverUrl = serverVal;
      if (localVal) localStorage.setItem("copypy_local_url", localVal);
      else localStorage.removeItem("copypy_local_url");
      if (serverVal) localStorage.setItem("copypy_server_url", serverVal);
      else localStorage.removeItem("copypy_server_url");
      showToast("Saved endpoints — reconnecting…");
      state.reconnectDelay = 1000;
      if (state.ws) {
        state.switchingEndpoint = true;
        try { state.ws.close(); } catch {}
        state.ws = null;
        state.switchingEndpoint = false;
      }
      connectWebSocket();
    });
  }

  // Reconnect quickly when iPad wakes from sleep or switches back to the PWA
  document.addEventListener("visibilitychange", async () => {
    if (document.visibilityState === "visible") {
      if (!state.ws || state.ws.readyState === WebSocket.CLOSED) {
        connectWebSocket();
      } else if (state.activeMode === "server" && state.localUrl) {
        const res = await probeEndpoint(state.localUrl, 1500);
        if (res.reachable && res.authorized) {
          showToast("Switched back to Local PC");
          switchToEndpoint(state.localUrl, "local");
          return;
        }
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({ type: "ping" }));
        }
      } else if (state.ws.readyState === WebSocket.OPEN) {
        state.ws.send(JSON.stringify({ type: "ping" }));
      }
    }
  });

  // --- Bootstrap ---
  function init() {
    if (!window.isSecureContext) {
      el.insecureBanner.classList.remove("hidden");
    }

    // Grab ?pin=, ?local=, ?server= from URL if present, save them, and clean the URL bar
    const urlParams = new URLSearchParams(location.search);
    const urlPin = urlParams.get("pin");
    const urlLocal = urlParams.get("local");
    const urlServer = urlParams.get("server");
    let hadParams = false;

    if (urlPin !== null) {
      state.pin = urlPin.trim();
      localStorage.setItem("copypy_pin", state.pin);
      hadParams = true;
    } else {
      state.pin = localStorage.getItem("copypy_pin") || "";
    }

    if (urlLocal) {
      state.localUrl = normalizeEndpoint(urlLocal);
      localStorage.setItem("copypy_local_url", state.localUrl);
      hadParams = true;
    }
    if (urlServer) {
      state.serverUrl = normalizeEndpoint(urlServer);
      localStorage.setItem("copypy_server_url", state.serverUrl);
      hadParams = true;
    }

    // Seed whichever slot matches the origin we opened from
    if (location.origin && location.origin !== "null") {
      if (isLocalEndpoint(location.origin) && !state.localUrl) {
        state.localUrl = location.origin;
        localStorage.setItem("copypy_local_url", state.localUrl);
      } else if (!isLocalEndpoint(location.origin) && !state.serverUrl) {
        state.serverUrl = location.origin;
        localStorage.setItem("copypy_server_url", state.serverUrl);
      }
    }

    if (hadParams) {
      const cleanUrl = location.pathname + location.hash;
      history.replaceState(null, "", cleanUrl);
    }

    renderSettings();

    // Register Service Worker for PWA installability
    if ("serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker.register("/sw.js").catch((err) => {
        console.warn("SW registration failed:", err);
      });
    }

    connectWebSocket();
  }

  init();
})();
