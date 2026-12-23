"use strict";

// --- Constants & Storage Keys ---
const STORAGE_HOST = "laptop_bridge_host";
const STORAGE_TOKEN = "laptop_bridge_token";
const STORAGE_SENS = "laptop_bridge_sensitivity";

const QUALITY_PRESETS = {
  fast: { fps: 10, quality: 45, max_width: 854 },
  balanced: { fps: 15, quality: 65, max_width: 1280 },
  hd: { fps: 20, quality: 82, max_width: 1920 }
};

const APP_ICONS = {
  browser: "🌐",
  explorer: "📁",
  taskmgr: "📊",
  notepad: "📝",
  terminal: "💻",
  cmd: "⌨️",
  calculator: "🧮",
  settings: "⚙️",
  vscode: "🧩",
  snippingtool: "✂️"
};

// --- Application State ---
let wsInput = null;
let wsInputReconnectTimer = null;
let wsInputAttempts = 0;
let wsPingTimer = null;
let allowInputReconnect = false;

let wsScreen = null;
let wsScreenReconnectTimer = null;
let isScreenStreaming = false;
let isScreenPaused = false;
let screenCursorEnabled = true;
let screenClickMode = "left";
let screenMonitor = 1;
let screenQualityPreset = "balanced";
let screenZoom = 1;
let screenFrameCount = 0;
let screenLastFpsTick = performance.now();
let screenRenderBusy = false;
let screenImageWidth = 0;
let screenImageHeight = 0;

let systemInfo = null;
let telemetryTimer = null;
let activeTab = "tab-home";
let isAuthenticated = false;
let pinRequired = false;

let dragLockEnabled = false;
const activeMods = new Set();
let touchSensitivity = 1.6;
let confirmResolver = null;
let brightnessDebounce = null;
let volumeDebounce = null;

// --- Base URLs & Auth Helpers ---
function getBaseUrls() {
  const customHost = (localStorage.getItem(STORAGE_HOST) || "").trim();
  if (customHost) {
    const cleanHost = customHost.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
    const isHttps = /^https/i.test(customHost) || !/^(localhost|127\.0\.0\.1|\d+\.\d+\.\d+\.\d+)/.test(cleanHost);
    const scheme = /^http:\/\//i.test(customHost) ? "http" : (isHttps ? "https" : "http");
    const wsScheme = scheme === "https" ? "wss" : "ws";
    return {
      httpBase: `${scheme}://${cleanHost}`,
      wsBase: `${wsScheme}://${cleanHost}`
    };
  }
  const protocol = window.location.protocol === "https:" ? "https" : "http";
  const wsProtocol = window.location.protocol === "https:" ? "wss" : "ws";
  return {
    httpBase: `${protocol}://${window.location.host}`,
    wsBase: `${wsProtocol}://${window.location.host}`
  };
}

function getToken() {
  return localStorage.getItem(STORAGE_TOKEN) || "";
}

function setToken(token) {
  if (token) {
    localStorage.setItem(STORAGE_TOKEN, token);
  } else {
    localStorage.removeItem(STORAGE_TOKEN);
  }
}

function getWsUrl(path) {
  const { wsBase } = getBaseUrls();
  const token = getToken();
  const sep = path.includes("?") ? "&" : "?";
  const query = token ? `${sep}token=${encodeURIComponent(token)}` : "";
  return `${wsBase}${path}${query}`;
}

async function apiFetch(path, options = {}) {
  const { httpBase } = getBaseUrls();
  const { silent = false, skipAuthRedirect = false, headers: customHeaders, ...rest } = options;
  const headers = new Headers(customHeaders || {});
  const token = getToken();
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (rest.body && !(rest.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response;
  try {
    response = await fetch(`${httpBase}${path}`, { ...rest, headers });
  } catch (err) {
    const msg = err && err.message ? err.message : "Network error";
    if (!silent) showToast(`Connection error: ${msg}`, "error");
    throw err;
  }

  if (response.status === 401 && !skipAuthRedirect) {
    setToken("");
    isAuthenticated = false;
    pinRequired = true;
    stopAllStreamsAndTimers();
    showAuthOverlay("Session expired. Enter your security PIN.");
    const err = new Error("Authentication required");
    err.status = 401;
    throw err;
  }

  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const ct = response.headers.get("content-type") || "";
      if (ct.includes("application/json")) {
        const body = await response.json();
        message = body.detail || body.message || body.error || message;
      } else {
        const text = await response.text();
        if (text) message = text.slice(0, 140);
      }
    } catch {
      // keep default message
    }
    if (!silent) showToast(message, "error");
    const err = new Error(message);
    err.status = response.status;
    throw err;
  }

  const ct = response.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    return response.json();
  }
  return response;
}

// --- Toast & Custom Modals ---
function showToast(message, type = "info", duration = 2800) {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  const icons = { success: "✓", error: "⚠", warning: "!", info: "ℹ" };
  const iconSpan = document.createElement("span");
  iconSpan.textContent = icons[type] || "ℹ";
  const textSpan = document.createElement("span");
  textSpan.textContent = String(message);
  el.appendChild(iconSpan);
  el.appendChild(textSpan);
  container.appendChild(el);

  while (container.children.length > 4) {
    container.removeChild(container.firstChild);
  }

  setTimeout(() => {
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 220);
  }, duration);
}

function showConfirmModal(title, message, okLabel = "Confirm") {
  const modal = document.getElementById("confirm-modal");
  document.getElementById("confirm-title").textContent = title;
  document.getElementById("confirm-message").textContent = message;
  document.getElementById("btn-confirm-ok").textContent = okLabel;
  modal.classList.add("active");

  return new Promise((resolve) => {
    confirmResolver = resolve;
  });
}

function closeConfirmModal(result) {
  const modal = document.getElementById("confirm-modal");
  modal.classList.remove("active");
  if (confirmResolver) {
    const fn = confirmResolver;
    confirmResolver = null;
    fn(result);
  }
}

function showAuthOverlay(errorMessage = "") {
  const overlay = document.getElementById("auth-overlay");
  const errEl = document.getElementById("auth-error");
  const input = document.getElementById("auth-pin-input");
  overlay.classList.add("active");
  if (errorMessage) {
    errEl.textContent = errorMessage;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
  }
  setTimeout(() => input.focus(), 60);
}

function hideAuthOverlay() {
  document.getElementById("auth-overlay").classList.remove("active");
  document.getElementById("auth-error").classList.add("hidden");
  document.getElementById("auth-pin-input").value = "";
}

// --- Haptics & Helpers ---
function vibrate(ms = 14) {
  try {
    if (navigator.vibrate) navigator.vibrate(ms);
  } catch {
    // ignore unsupported haptic errors
  }
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let val = bytes / 1024;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val.toFixed(val >= 10 ? 1 : 2)} ${units[idx]}`;
}

function formatUptime(totalSeconds) {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return "--";
  const sec = Math.floor(totalSeconds);
  const days = Math.floor(sec / 86400);
  const hrs = Math.floor((sec % 86400) / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  if (days > 0) return `${days}d ${hrs}h ${mins}m`;
  if (hrs > 0) return `${hrs}h ${mins}m`;
  return `${mins}m`;
}

async function copyText(text, label = "Value") {
  if (!text || text === "Detecting..." || text === "...") {
    showToast(`${label} not available yet`, "warning");
    return;
  }
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const tmp = document.createElement("textarea");
      tmp.value = text;
      tmp.style.position = "fixed";
      tmp.style.opacity = "0";
      document.body.appendChild(tmp);
      tmp.select();
      document.execCommand("copy");
      tmp.remove();
    }
    showToast(`${label} copied`, "success");
    vibrate(15);
  } catch {
    showToast(`Failed to copy ${label}`, "error");
  }
}

// --- Connection Status UI ---
function setConnectionState(state, label) {
  const badge = document.getElementById("status-badge");
  const text = document.getElementById("status-text");
  const pingEl = document.getElementById("ping-ms");
  text.textContent = label;
  if (state === "online") {
    badge.classList.add("online");
  } else {
    badge.classList.remove("online");
    pingEl.classList.add("hidden");
  }
}

// --- Input WebSocket with Ping & Exponential Backoff ---
function connectInputWS() {
  allowInputReconnect = true;
  if (wsInput && (wsInput.readyState === WebSocket.OPEN || wsInput.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(wsInputReconnectTimer);
  setConnectionState("offline", wsInputAttempts > 0 ? "Reconnecting" : "Connecting");

  try {
    wsInput = new WebSocket(getWsUrl("/ws/input"));
  } catch {
    scheduleInputReconnect();
    return;
  }

  wsInput.onopen = () => {
    wsInputAttempts = 0;
    setConnectionState("online", "Connected");
    startPingLoop();
    sendPing();
  };

  wsInput.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "pong" && typeof msg.ts === "number") {
        const rtt = Math.max(0, Math.round(Date.now() - msg.ts));
        const pingEl = document.getElementById("ping-ms");
        pingEl.textContent = `${rtt}ms`;
        pingEl.classList.remove("hidden");
      } else if (msg.type === "error" && msg.message) {
        showToast(msg.message, "error");
      }
    } catch {
      // ignore non-JSON frames
    }
  };

  wsInput.onclose = (event) => {
    stopPingLoop();
    wsInput = null;
    if (event.code === 4401) {
      setToken("");
      isAuthenticated = false;
      pinRequired = true;
      stopAllStreamsAndTimers();
      setConnectionState("offline", "Locked");
      showAuthOverlay("Authentication required. Please sign in.");
      return;
    }
    setConnectionState("offline", "Offline");
    if (allowInputReconnect) scheduleInputReconnect();
  };

  wsInput.onerror = () => {
    if (wsInput && wsInput.readyState !== WebSocket.CLOSED) {
      wsInput.close();
    }
  };
}

function disconnectInputWS() {
  allowInputReconnect = false;
  clearTimeout(wsInputReconnectTimer);
  stopPingLoop();
  if (wsInput) {
    wsInput.close();
    wsInput = null;
  }
}

function scheduleInputReconnect() {
  clearTimeout(wsInputReconnectTimer);
  const delay = Math.min(1000 * Math.pow(2, wsInputAttempts), 10000);
  wsInputAttempts += 1;
  wsInputReconnectTimer = setTimeout(() => {
    if (allowInputReconnect && isAuthenticated) connectInputWS();
  }, delay);
}

function sendPing() {
  sendInput({ type: "ping", ts: Date.now() });
}

function startPingLoop() {
  stopPingLoop();
  wsPingTimer = setInterval(sendPing, 5000);
}

function stopPingLoop() {
  if (wsPingTimer) {
    clearInterval(wsPingTimer);
    wsPingTimer = null;
  }
}

function sendInput(payload) {
  if (wsInput && wsInput.readyState === WebSocket.OPEN) {
    wsInput.send(JSON.stringify(payload));
    return true;
  }
  return false;
}

function stopAllStreamsAndTimers() {
  stopTelemetryPolling();
  stopScreenStream();
  disconnectInputWS();
}

// --- Auth Boot Flow ---
async function checkAuthAndBoot() {
  try {
    const status = await apiFetch("/api/auth/status", {
      silent: true,
      skipAuthRedirect: true
    });
    pinRequired = Boolean(status.pin_required);
    isAuthenticated = !pinRequired || Boolean(status.authenticated);
    updateAuthUI();

    if (pinRequired && !isAuthenticated) {
      setConnectionState("offline", "Locked");
      showAuthOverlay();
      return;
    }

    hideAuthOverlay();
    await onAuthenticated();
  } catch {
    setConnectionState("offline", "Offline");
    showToast("Could not reach laptop bridge", "error");
    // Allow user to open Setup tab and change tunnel URL
    updateAuthUI();
  }
}

async function onAuthenticated() {
  isAuthenticated = true;
  connectInputWS();
  await fetchSystemInfo();
  if (activeTab === "tab-home") {
    startTelemetryPolling();
  } else if (activeTab === "tab-tools") {
    refreshToolsData();
  } else if (activeTab === "tab-screen") {
    startScreenStream();
  }
}

function updateAuthUI() {
  const pill = document.getElementById("auth-status-pill");
  const removeBtn = document.getElementById("btn-remove-server-pin");
  const logoutBtn = document.getElementById("btn-logout");
  if (pinRequired) {
    pill.textContent = "Enabled";
    pill.className = "badge ok-badge";
    removeBtn.disabled = false;
    logoutBtn.disabled = false;
  } else {
    pill.textContent = "Off";
    pill.className = "badge subtle";
    removeBtn.disabled = true;
    logoutBtn.disabled = true;
  }
}

async function handleAuthLogin() {
  const input = document.getElementById("auth-pin-input");
  const errEl = document.getElementById("auth-error");
  const submitBtn = document.getElementById("btn-auth-submit");
  const pin = input.value;
  if (!pin) {
    errEl.textContent = "Please enter your PIN.";
    errEl.classList.remove("hidden");
    return;
  }

  submitBtn.disabled = true;
  errEl.classList.add("hidden");
  try {
    const res = await apiFetch("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ pin }),
      silent: true,
      skipAuthRedirect: true
    });
    if (res.token) {
      setToken(res.token);
      hideAuthOverlay();
      showToast("Unlocked dashboard", "success");
      await onAuthenticated();
    }
  } catch (err) {
    errEl.textContent = err.message || "Invalid PIN";
    errEl.classList.remove("hidden");
    input.select();
  } finally {
    submitBtn.disabled = false;
  }
}

// --- Fetch System Info & Populate Dynamic UI ---
async function fetchSystemInfo() {
  try {
    const data = await apiFetch("/api/info", { silent: true });
    systemInfo = data;
    const sys = data.system || {};

    document.getElementById("info-hostname").textContent = sys.hostname || "Laptop Bridge";
    document.getElementById("info-ip").textContent = sys.primary_ip || "Unknown IP";

    const port = window.location.port || "8000";
    const mdnsUrl = sys.mdns_url || (sys.mdns_hostname ? `http://${sys.mdns_hostname}:${port}` : "");
    document.getElementById("setup-mdns-url").textContent = mdnsUrl || "Unavailable";
    document.getElementById("wol-guide-ip").textContent = sys.primary_ip || "Unknown";
    document.getElementById("wol-guide-mac").textContent = sys.mac_address || "Unknown";
    document.getElementById("wol-broadcast").textContent = sys.broadcast_ip || "255.255.255.255";
    document.getElementById("wol-port").textContent = String(sys.wol_port || 9);

    pinRequired = Boolean(data.has_pin_protection);
    updateAuthUI();

    const unlockPill = document.getElementById("unlock-pin-status");
    const clearPinBtn = document.getElementById("btn-clear-pin");
    if (data.has_saved_unlock_pin) {
      unlockPill.textContent = "Saved";
      unlockPill.className = "badge ok-badge";
      clearPinBtn.disabled = false;
    } else {
      unlockPill.textContent = "Not saved";
      unlockPill.className = "badge subtle";
      clearPinBtn.disabled = true;
    }

    // Populate monitors dropdown
    populateMonitors(data.screen && Array.isArray(data.screen.monitors) ? data.screen.monitors : []);

    // Populate dynamic app launchers
    renderAppLaunchers(Array.isArray(data.apps) ? data.apps : []);
  } catch (err) {
    if (err.status !== 401) {
      showToast("Failed to load laptop info", "error");
    }
  }
}

function populateMonitors(monitors) {
  const select = document.getElementById("screen-monitor");
  const prev = select.value || String(screenMonitor);
  select.innerHTML = "";

  const list = monitors.length > 0
    ? monitors
    : [{ index: 1, width: 0, height: 0, is_primary: true }];

  list.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = String(m.index);
    const dims = m.width && m.height ? ` (${m.width}×${m.height})` : "";
    opt.textContent = `Display ${m.index}${m.is_primary ? " ★" : ""}${dims}`;
    select.appendChild(opt);
  });

  if ([...select.options].some((o) => o.value === prev)) {
    select.value = prev;
    screenMonitor = Number(prev);
  } else {
    select.value = select.options[0].value;
    screenMonitor = Number(select.value);
  }
}

function renderAppLaunchers(apps) {
  const grid = document.getElementById("apps-grid");
  const count = document.getElementById("apps-count");
  grid.innerHTML = "";
  count.textContent = `${apps.length} app${apps.length === 1 ? "" : "s"}`;

  if (apps.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No apps configured";
    grid.appendChild(empty);
    return;
  }

  apps.forEach((app) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "app-btn";

    const icon = document.createElement("span");
    icon.className = "btn-icon";
    icon.textContent = app.icon || APP_ICONS[app.id] || "🚀";

    const title = document.createElement("span");
    title.className = "btn-title";
    title.textContent = app.label || app.id;

    btn.appendChild(icon);
    btn.appendChild(title);

    btn.addEventListener("click", async () => {
      try {
        await apiFetch(`/api/apps/${encodeURIComponent(app.id)}`, { method: "POST" });
        showToast(`Launched ${app.label || app.id}`, "success");
        vibrate(18);
      } catch {
        // toast already shown by apiFetch
      }
    });

    grid.appendChild(btn);
  });
}

// --- Telemetry Polling (Tab Home) ---
function applyBarColor(barEl, percent, invertGood = false) {
  barEl.classList.remove("accent-cyan", "accent-indigo", "accent-violet", "accent-emerald", "accent-amber", "accent-danger");
  if (invertGood) {
    if (percent <= 20) barEl.classList.add("accent-danger");
    else if (percent <= 40) barEl.classList.add("accent-amber");
    else barEl.classList.add("accent-emerald");
  } else {
    if (percent >= 90) barEl.classList.add("accent-danger");
    else if (percent >= 75) barEl.classList.add("accent-amber");
    else barEl.classList.add("accent-cyan");
  }
}

async function fetchTelemetry() {
  if (!isAuthenticated || document.hidden || activeTab !== "tab-home") return;
  try {
    const stats = await apiFetch("/api/stats", { silent: true });

    const cpu = Math.round(Number(stats.cpu_percent || 0));
    document.getElementById("stat-cpu-val").textContent = `${cpu}%`;
    const cpuBar = document.getElementById("stat-cpu-bar");
    cpuBar.style.width = `${Math.min(100, Math.max(0, cpu))}%`;
    applyBarColor(cpuBar, cpu);

    const mem = stats.memory || {};
    const memPct = Math.round(Number(mem.percent || 0));
    document.getElementById("stat-ram-val").textContent = `${memPct}%`;
    document.getElementById("stat-ram-sub").textContent = `${mem.used_gb ?? "--"} / ${mem.total_gb ?? "--"} GB`;
    const ramBar = document.getElementById("stat-ram-bar");
    ramBar.style.width = `${Math.min(100, Math.max(0, memPct))}%`;
    if (memPct >= 88) applyBarColor(ramBar, memPct);

    const disk = stats.disk || {};
    const diskPct = Math.round(Number(disk.percent || 0));
    document.getElementById("stat-disk-val").textContent = `${diskPct}%`;
    document.getElementById("stat-disk-sub").textContent = `${disk.used_gb ?? "--"} / ${disk.total_gb ?? "--"} GB`;
    const diskBar = document.getElementById("stat-disk-bar");
    diskBar.style.width = `${Math.min(100, Math.max(0, diskPct))}%`;
    if (diskPct >= 90) applyBarColor(diskBar, diskPct);

    const bat = stats.battery || {};
    const batBar = document.getElementById("stat-bat-bar");
    if (bat.available && typeof bat.percent === "number") {
      const bp = Math.round(bat.percent);
      document.getElementById("stat-bat-val").textContent = `${bp}%`;
      document.getElementById("stat-bat-sub").textContent = bat.plugged_in ? "⚡ Charging / AC" : "On battery";
      batBar.style.width = `${Math.min(100, Math.max(0, bp))}%`;
      applyBarColor(batBar, bp, true);
    } else {
      document.getElementById("stat-bat-val").textContent = "AC";
      document.getElementById("stat-bat-sub").textContent = "No battery detected";
      batBar.style.width = "100%";
      applyBarColor(batBar, 100, true);
    }

    document.getElementById("stat-uptime").textContent = formatUptime(stats.uptime_seconds);
    document.getElementById("telemetry-updated").textContent = "Live";
  } catch {
    document.getElementById("telemetry-updated").textContent = "Stale";
  }
}

function startTelemetryPolling() {
  stopTelemetryPolling();
  fetchTelemetry();
  telemetryTimer = setInterval(fetchTelemetry, 3000);
}

function stopTelemetryPolling() {
  if (telemetryTimer) {
    clearInterval(telemetryTimer);
    telemetryTimer = null;
  }
}

// --- Tab Navigation ---
function switchTab(target) {
  activeTab = target;
  document.querySelectorAll(".nav-item").forEach((n) => {
    n.classList.toggle("active", n.getAttribute("data-tab") === target);
  });
  document.querySelectorAll(".tab-pane").forEach((p) => {
    p.classList.toggle("active", p.id === target);
  });

  if (target === "tab-home" && isAuthenticated) {
    startTelemetryPolling();
  } else {
    stopTelemetryPolling();
  }

  if (target === "tab-screen" && isAuthenticated) {
    startScreenStream();
  } else {
    stopScreenStream();
  }

  if (target === "tab-tools" && isAuthenticated) {
    refreshToolsData();
  }
}

// --- Power & Unlock ---
async function callPowerAPI(action, pin = null) {
  try {
    const payload = { action };
    if (pin !== null) payload.pin = pin;
    const data = await apiFetch("/api/power", {
      method: "POST",
      body: JSON.stringify(payload)
    });
    showToast(data.message || `Executed: ${action}`, "success");
    vibrate(20);
  } catch {
    // error toast already displayed by apiFetch
  }
}

// --- Touchpad & Keyboard ---
function initTouchpad() {
  const touchpad = document.getElementById("touchpad");
  const ripple = document.getElementById("touch-ripple");
  const sensSlider = document.getElementById("touch-sensitivity");
  const sensVal = document.getElementById("touch-sensitivity-val");
  const dragBtn = document.getElementById("btn-drag-lock");

  const storedSens = parseFloat(localStorage.getItem(STORAGE_SENS) || "1.6");
  if (Number.isFinite(storedSens) && storedSens >= 0.5 && storedSens <= 3.5) {
    touchSensitivity = storedSens;
  }
  sensSlider.value = String(touchSensitivity);
  sensVal.textContent = `${touchSensitivity.toFixed(1)}x`;

  sensSlider.addEventListener("input", () => {
    touchSensitivity = parseFloat(sensSlider.value) || 1.6;
    sensVal.textContent = `${touchSensitivity.toFixed(1)}x`;
    localStorage.setItem(STORAGE_SENS, String(touchSensitivity));
  });

  dragBtn.addEventListener("click", () => {
    dragLockEnabled = !dragLockEnabled;
    dragBtn.classList.toggle("active", dragLockEnabled);
    dragBtn.setAttribute("aria-pressed", String(dragLockEnabled));
    touchpad.classList.toggle("drag-active", dragLockEnabled);
    sendInput({ type: dragLockEnabled ? "mousedown" : "mouseup", button: "left" });
    showToast(dragLockEnabled ? "Drag lock ON" : "Drag lock OFF", "info", 1600);
    vibrate(20);
  });

  function showRipple(clientX, clientY) {
    const rect = touchpad.getBoundingClientRect();
    ripple.style.left = `${clientX - rect.left}px`;
    ripple.style.top = `${clientY - rect.top}px`;
    ripple.classList.add("show");
    clearTimeout(ripple._t);
    ripple._t = setTimeout(() => ripple.classList.remove("show"), 200);
  }

  // Touch state
  let lastTouchX = 0;
  let lastTouchY = 0;
  let touchStartTime = 0;
  let maxTouches = 0;
  let isMoving = false;
  let lastTapTime = 0;
  let scrollAccumY = 0;
  let scrollAccumX = 0;

  touchpad.addEventListener("touchstart", (e) => {
    e.preventDefault();
    const count = e.touches.length;
    if (count === 1 && maxTouches === 0) {
      touchStartTime = Date.now();
      isMoving = false;
      scrollAccumY = 0;
      scrollAccumX = 0;
      lastTouchX = e.touches[0].clientX;
      lastTouchY = e.touches[0].clientY;
    } else if (count >= 2) {
      lastTouchX = (e.touches[0].clientX + e.touches[1].clientX) / 2;
      lastTouchY = (e.touches[0].clientY + e.touches[1].clientY) / 2;
    }
    maxTouches = Math.max(maxTouches, count);
  }, { passive: false });

  touchpad.addEventListener("touchmove", (e) => {
    e.preventDefault();
    if (e.touches.length === 1 && maxTouches === 1) {
      const cx = e.touches[0].clientX;
      const cy = e.touches[0].clientY;
      const dx = (cx - lastTouchX) * touchSensitivity;
      const dy = (cy - lastTouchY) * touchSensitivity;
      if (Math.abs(dx) > 0.4 || Math.abs(dy) > 0.4) {
        isMoving = true;
        sendInput({ type: "move", dx, dy });
        lastTouchX = cx;
        lastTouchY = cy;
      }
    } else if (e.touches.length >= 2) {
      const cx = (e.touches[0].clientX + e.touches[1].clientX) / 2;
      const cy = (e.touches[0].clientY + e.touches[1].clientY) / 2;
      const dx = cx - lastTouchX;
      const dy = cy - lastTouchY;
      lastTouchX = cx;
      lastTouchY = cy;

      if (Math.abs(dx) > 0.8 || Math.abs(dy) > 0.8) {
        isMoving = true;
        scrollAccumY += dy;
        scrollAccumX += dx;
        if (Math.abs(scrollAccumY) >= 12) {
          const steps = Math.trunc(scrollAccumY / 12);
          sendInput({ type: "scroll", dy: steps * 2 });
          scrollAccumY -= steps * 12;
        }
        if (Math.abs(scrollAccumX) >= 16) {
          const hsteps = Math.trunc(scrollAccumX / 16);
          sendInput({ type: "hscroll", dx: hsteps * 2 });
          scrollAccumX -= hsteps * 16;
        }
      }
    }
  }, { passive: false });

  touchpad.addEventListener("touchend", (e) => {
    e.preventDefault();
    if (e.touches.length > 0) return;
    const duration = Date.now() - touchStartTime;
    const touch = e.changedTouches[0];

    if (!isMoving && duration < 260) {
      if (maxTouches === 1) {
        const now = Date.now();
        if (touch) showRipple(touch.clientX, touch.clientY);
        if (now - lastTapTime < 280) {
          sendInput({ type: "dblclick", button: "left" });
          lastTapTime = 0;
          vibrate(25);
        } else {
          sendInput({ type: "click", button: "left" });
          lastTapTime = now;
          vibrate(14);
        }
      } else if (maxTouches >= 2) {
        sendInput({ type: "click", button: "right" });
        vibrate(28);
      }
    }
    maxTouches = 0;
    isMoving = false;
  }, { passive: false });

  touchpad.addEventListener("touchcancel", () => {
    maxTouches = 0;
    isMoving = false;
  });

  // Pointer / mouse fallback for desktop browsers
  let pointerDown = false;
  let pointerMoved = false;
  let pLastX = 0;
  let pLastY = 0;
  let pStartTime = 0;

  touchpad.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "touch") return;
    pointerDown = true;
    pointerMoved = false;
    pLastX = e.clientX;
    pLastY = e.clientY;
    pStartTime = Date.now();
    touchpad.setPointerCapture(e.pointerId);
  });

  touchpad.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch" || !pointerDown) return;
    const dx = (e.clientX - pLastX) * touchSensitivity;
    const dy = (e.clientY - pLastY) * touchSensitivity;
    if (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) {
      pointerMoved = true;
      sendInput({ type: "move", dx, dy });
      pLastX = e.clientX;
      pLastY = e.clientY;
    }
  });

  touchpad.addEventListener("pointerup", (e) => {
    if (e.pointerType === "touch" || !pointerDown) return;
    pointerDown = false;
    if (!pointerMoved && Date.now() - pStartTime < 260) {
      const btn = e.button === 2 ? "right" : "left";
      sendInput({ type: "click", button: btn });
      showRipple(e.clientX, e.clientY);
    }
  });

  touchpad.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
      sendInput({ type: "scroll", dy: e.deltaY > 0 ? -3 : 3 });
    } else {
      sendInput({ type: "hscroll", dx: e.deltaX > 0 ? 3 : -3 });
    }
  }, { passive: false });

  touchpad.addEventListener("contextmenu", (e) => e.preventDefault());

  // Mouse click buttons
  document.getElementById("btn-left-click").addEventListener("click", () => {
    sendInput({ type: "click", button: "left" });
    vibrate(14);
  });
  document.getElementById("btn-right-click").addEventListener("click", () => {
    sendInput({ type: "click", button: "right" });
    vibrate(22);
  });

  // Sticky modifier buttons
  function clearModifiers() {
    activeMods.clear();
    document.querySelectorAll(".mod-btn").forEach((b) => {
      b.classList.remove("active");
      b.setAttribute("aria-pressed", "false");
    });
  }

  document.querySelectorAll(".mod-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mod = btn.getAttribute("data-mod");
      if (activeMods.has(mod)) {
        activeMods.delete(mod);
        btn.classList.remove("active");
        btn.setAttribute("aria-pressed", "false");
      } else {
        activeMods.add(mod);
        btn.classList.add("active");
        btn.setAttribute("aria-pressed", "true");
      }
      vibrate(12);
    });
  });

  // Quick keys & hotkeys (combine with sticky modifiers)
  document.querySelectorAll(".key-btn[data-key], .key-btn[data-hotkey]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const hotkey = btn.getAttribute("data-hotkey");
      const key = btn.getAttribute("data-key");
      if (hotkey) {
        const keys = [...new Set([...activeMods, ...hotkey.split("+")])];
        sendInput({ type: "hotkey", keys });
        clearModifiers();
      } else if (key) {
        if (activeMods.size > 0) {
          sendInput({ type: "hotkey", keys: [...activeMods, key] });
          clearModifiers();
        } else {
          sendInput({ type: "key", key });
        }
      }
      vibrate(14);
    });
  });

  // Unicode text sender
  const textInput = document.getElementById("text-input");
  function sendTypedText(pressEnter = false) {
    const text = textInput.value;
    if (!text && !pressEnter) return;
    if (text) {
      sendInput({ type: "type", text });
      textInput.value = "";
    }
    if (pressEnter) {
      sendInput({ type: "key", key: "enter" });
    }
    vibrate(16);
  }

  document.getElementById("btn-send-text").addEventListener("click", () => sendTypedText(false));
  document.getElementById("btn-send-enter").addEventListener("click", () => sendTypedText(true));
  textInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      sendTypedText(true);
    }
  });
}

// --- Live Screen Mirror ---
function sendScreenConfig() {
  if (!wsScreen || wsScreen.readyState !== WebSocket.OPEN) return;
  const preset = QUALITY_PRESETS[screenQualityPreset] || QUALITY_PRESETS.balanced;
  wsScreen.send(JSON.stringify({
    fps: preset.fps,
    quality: preset.quality,
    max_width: preset.max_width,
    monitor: screenMonitor,
    paused: isScreenPaused,
    cursor: screenCursorEnabled
  }));
}

function setScreenStatusUI(text, mode = "live") {
  const pill = document.getElementById("screen-status");
  pill.textContent = text;
  pill.className = "badge";
  if (mode === "paused") pill.classList.add("paused-badge");
  else if (mode === "live") pill.classList.add("live-badge");
  else pill.classList.add("subtle");
}

function renderScreenBlob(blob) {
  if (screenRenderBusy || !isScreenStreaming) return;
  const canvas = document.getElementById("screen-canvas");
  const ctx = canvas.getContext("2d");
  const placeholder = document.getElementById("screen-placeholder");
  screenRenderBusy = true;

  const markFrame = (w, h) => {
    screenImageWidth = w;
    screenImageHeight = h;
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    placeholder.classList.add("hidden");
    screenFrameCount += 1;
    const now = performance.now();
    if (now - screenLastFpsTick >= 1000) {
      const fps = Math.round((screenFrameCount * 1000) / (now - screenLastFpsTick));
      document.getElementById("screen-fps").textContent = `${fps} FPS`;
      screenFrameCount = 0;
      screenLastFpsTick = now;
    }
  };

  if (typeof createImageBitmap === "function") {
    createImageBitmap(blob)
      .then((bitmap) => {
        try {
          markFrame(bitmap.width, bitmap.height);
          ctx.drawImage(bitmap, 0, 0);
        } finally {
          if (typeof bitmap.close === "function") bitmap.close();
          screenRenderBusy = false;
        }
      })
      .catch(() => {
        screenRenderBusy = false;
      });
  } else {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      try {
        markFrame(img.width, img.height);
        ctx.drawImage(img, 0, 0);
      } finally {
        URL.revokeObjectURL(url);
        screenRenderBusy = false;
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      screenRenderBusy = false;
    };
    img.src = url;
  }
}

function startScreenStream() {
  if (wsScreen && (wsScreen.readyState === WebSocket.OPEN || wsScreen.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(wsScreenReconnectTimer);
  isScreenStreaming = true;
  screenFrameCount = 0;
  screenLastFpsTick = performance.now();
  setScreenStatusUI("● Connecting", "idle");
  document.getElementById("screen-placeholder-text").textContent = "Connecting to desktop stream...";
  document.getElementById("screen-placeholder").classList.remove("hidden");

  try {
    wsScreen = new WebSocket(getWsUrl("/ws/screen"));
  } catch {
    setScreenStatusUI("● Error", "paused");
    return;
  }
  wsScreen.binaryType = "blob";

  wsScreen.onopen = () => {
    setScreenStatusUI(isScreenPaused ? "● Paused" : "● Live", isScreenPaused ? "paused" : "live");
    sendScreenConfig();
  };

  wsScreen.onmessage = (event) => {
    if (!isScreenStreaming || isScreenPaused) return;
    if (event.data instanceof Blob) {
      renderScreenBlob(event.data);
    }
  };

  wsScreen.onclose = (event) => {
    wsScreen = null;
    if (event.code === 4401) {
      setToken("");
      isAuthenticated = false;
      pinRequired = true;
      stopAllStreamsAndTimers();
      showAuthOverlay("Authentication required.");
      return;
    }
    if (isScreenStreaming) {
      setScreenStatusUI("● Reconnecting", "paused");
      wsScreenReconnectTimer = setTimeout(startScreenStream, 1500);
    } else {
      setScreenStatusUI("● Idle", "idle");
      document.getElementById("screen-fps").textContent = "0 FPS";
    }
  };

  wsScreen.onerror = () => {
    if (wsScreen && wsScreen.readyState !== WebSocket.CLOSED) wsScreen.close();
  };
}

function stopScreenStream() {
  isScreenStreaming = false;
  clearTimeout(wsScreenReconnectTimer);
  if (wsScreen) {
    wsScreen.close();
    wsScreen = null;
  }
  document.getElementById("screen-fps").textContent = "0 FPS";
  setScreenStatusUI("● Idle", "idle");
}

function initScreenMirror() {
  const canvas = document.getElementById("screen-canvas");
  const pauseBtn = document.getElementById("btn-screen-pause");
  const cursorBtn = document.getElementById("btn-screen-cursor");
  const fsBtn = document.getElementById("btn-screen-fullscreen");
  const screenCard = document.getElementById("screen-card");
  const monitorSel = document.getElementById("screen-monitor");
  const qualitySel = document.getElementById("screen-quality");

  // Exact tap-to-click mapping accounting for object-fit: contain letterboxing
  canvas.addEventListener("click", (e) => {
    if (!screenImageWidth || !screenImageHeight) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const imgAspect = screenImageWidth / screenImageHeight;
    const rectAspect = rect.width / rect.height;
    let renderW = rect.width;
    let renderH = rect.height;
    let offsetX = 0;
    let offsetY = 0;

    if (rectAspect > imgAspect) {
      renderH = rect.height;
      renderW = renderH * imgAspect;
      offsetX = (rect.width - renderW) / 2;
    } else {
      renderW = rect.width;
      renderH = renderW / imgAspect;
      offsetY = (rect.height - renderH) / 2;
    }

    const relX = e.clientX - rect.left - offsetX;
    const relY = e.clientY - rect.top - offsetY;
    if (relX < 0 || relY < 0 || relX > renderW || relY > renderH) return;

    const xNorm = Math.min(1, Math.max(0, relX / renderW));
    const yNorm = Math.min(1, Math.max(0, relY / renderH));
    const isDouble = screenClickMode === "double";
    const button = screenClickMode === "right" ? "right" : "left";

    sendInput({
      type: "click_at",
      x: xNorm,
      y: yNorm,
      button,
      double: isDouble,
      monitor: screenMonitor
    });
    vibrate(20);
  });

  // Click mode selector
  document.querySelectorAll("[data-click-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      screenClickMode = btn.getAttribute("data-click-mode");
      document.querySelectorAll("[data-click-mode]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      vibrate(12);
    });
  });

  // Pause / Resume
  pauseBtn.addEventListener("click", () => {
    isScreenPaused = !isScreenPaused;
    pauseBtn.textContent = isScreenPaused ? "Resume" : "Pause";
    pauseBtn.classList.toggle("active", isScreenPaused);
    setScreenStatusUI(isScreenPaused ? "● Paused" : "● Live", isScreenPaused ? "paused" : "live");
    if (isScreenPaused) document.getElementById("screen-fps").textContent = "0 FPS";
    sendScreenConfig();
  });

  // Cursor toggle
  cursorBtn.addEventListener("click", () => {
    screenCursorEnabled = !screenCursorEnabled;
    cursorBtn.classList.toggle("active", screenCursorEnabled);
    cursorBtn.setAttribute("aria-pressed", String(screenCursorEnabled));
    sendScreenConfig();
  });

  // Monitor select
  monitorSel.addEventListener("change", () => {
    screenMonitor = Number(monitorSel.value) || 1;
    sendScreenConfig();
  });

  // Quality preset select
  qualitySel.addEventListener("change", () => {
    screenQualityPreset = qualitySel.value || "balanced";
    sendScreenConfig();
    showToast(`Quality: ${screenQualityPreset.toUpperCase()}`, "info", 1400);
  });

  // Zoom controls
  document.querySelectorAll("[data-zoom]").forEach((btn) => {
    btn.addEventListener("click", () => {
      screenZoom = parseFloat(btn.getAttribute("data-zoom")) || 1;
      document.querySelectorAll("[data-zoom]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      canvas.style.width = `${Math.round(screenZoom * 100)}%`;
      canvas.style.maxHeight = screenZoom > 1 ? "none" : "100%";
    });
  });

  // Fullscreen toggle (native with CSS fallback for iOS Safari)
  fsBtn.addEventListener("click", () => {
    const isFs = screenCard.classList.toggle("is-fullscreen");
    fsBtn.textContent = isFs ? "Exit Full" : "Fullscreen";
    try {
      if (isFs && screenCard.requestFullscreen) {
        screenCard.requestFullscreen().catch(() => {});
      } else if (!isFs && document.fullscreenElement && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    } catch {
      // CSS fullscreen fallback remains active
    }
  });

  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && screenCard.classList.contains("is-fullscreen")) {
      screenCard.classList.remove("is-fullscreen");
      fsBtn.textContent = "Fullscreen";
    }
  });
}

// --- Tools: Media, Volume, Brightness, Clipboard, Files ---
async function refreshToolsData() {
  await Promise.allSettled([
    fetchVolume(),
    fetchBrightness(),
    fetchFiles()
  ]);
}

async function callMediaAPI(action, level = null) {
  try {
    const payload = { action };
    if (level !== null) payload.level = level;
    const res = await apiFetch("/api/media", {
      method: "POST",
      body: JSON.stringify(payload)
    });
    vibrate(14);
    if (action === "vol_up" || action === "vol_down" || action === "mute") {
      setTimeout(() => fetchVolume(), 120);
    }
    return res;
  } catch {
    return null;
  }
}

async function fetchVolume() {
  try {
    const data = await apiFetch("/api/media/volume", { silent: true });
    const wrap = document.getElementById("volume-slider-wrap");
    const slider = document.getElementById("volume-slider");
    const val = document.getElementById("volume-val");
    if (data && data.supported && typeof data.level === "number") {
      wrap.classList.remove("hidden");
      slider.value = String(data.level);
      val.textContent = `${data.level}%`;
    } else {
      wrap.classList.add("hidden");
      val.textContent = "Keys";
    }
  } catch {
    document.getElementById("volume-slider-wrap").classList.add("hidden");
  }
}

async function fetchBrightness() {
  try {
    const data = await apiFetch("/api/brightness", { silent: true });
    const wrap = document.getElementById("brightness-slider-wrap");
    const unsupported = document.getElementById("brightness-unsupported");
    const slider = document.getElementById("brightness-slider");
    const val = document.getElementById("brightness-val");
    if (data && data.supported && typeof data.level === "number") {
      wrap.classList.remove("hidden");
      unsupported.classList.add("hidden");
      slider.value = String(data.level);
      val.textContent = `${data.level}%`;
    } else {
      wrap.classList.add("hidden");
      unsupported.classList.remove("hidden");
      val.textContent = "N/A";
    }
  } catch {
    document.getElementById("brightness-slider-wrap").classList.add("hidden");
    document.getElementById("brightness-unsupported").classList.remove("hidden");
  }
}

async function fetchFiles() {
  const listEl = document.getElementById("file-list");
  try {
    const data = await apiFetch("/api/files", { silent: true });
    const items = Array.isArray(data) ? data : (data.files || []);
    listEl.innerHTML = "";

    const regularFiles = items.filter((f) => !f.is_dir);
    if (regularFiles.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No shared files yet";
      listEl.appendChild(empty);
      return;
    }

    regularFiles.forEach((file) => {
      const row = document.createElement("div");
      row.className = "file-item";

      const meta = document.createElement("div");
      meta.className = "file-meta";
      const nameEl = document.createElement("div");
      nameEl.className = "file-name";
      nameEl.textContent = file.name;
      const subEl = document.createElement("div");
      subEl.className = "file-sub mono";
      subEl.textContent = formatBytes(file.size || 0);
      meta.appendChild(nameEl);
      meta.appendChild(subEl);

      const actions = document.createElement("div");
      actions.className = "file-actions";

      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "file-action-btn";
      dlBtn.textContent = "⬇";
      dlBtn.title = "Download";
      dlBtn.addEventListener("click", () => downloadFile(file.rel_path || file.name, file.name));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "file-action-btn del";
      delBtn.textContent = "✕";
      delBtn.title = "Delete";
      delBtn.addEventListener("click", async () => {
        const ok = await showConfirmModal("Delete File", `Delete "${file.name}" from shared folder?`, "Delete");
        if (!ok) return;
        try {
          await apiFetch(`/api/files?path=${encodeURIComponent(file.rel_path || file.name)}`, {
            method: "DELETE"
          });
          showToast(`Deleted ${file.name}`, "success");
          fetchFiles();
        } catch {
          // toast already handled
        }
      });

      actions.appendChild(dlBtn);
      actions.appendChild(delBtn);
      row.appendChild(meta);
      row.appendChild(actions);
      listEl.appendChild(row);
    });
  } catch {
    listEl.innerHTML = "";
    const errEl = document.createElement("div");
    errEl.className = "empty-state";
    errEl.textContent = "Unable to load shared files";
    listEl.appendChild(errEl);
  }
}

async function downloadFile(relPath, fileName) {
  try {
    const res = await apiFetch(`/api/files/download?path=${encodeURIComponent(relPath)}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fileName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(`Downloaded ${fileName}`, "success");
  } catch {
    // toast shown by apiFetch
  }
}

async function uploadSelectedFile(file) {
  if (!file) return;
  const wrap = document.getElementById("upload-progress-wrap");
  const bar = document.getElementById("upload-progress-bar");
  const pctText = document.getElementById("upload-progress-text");
  wrap.classList.remove("hidden");
  bar.style.width = "10%";
  pctText.textContent = "Uploading...";

  const formData = new FormData();
  formData.append("file", file);

  try {
    bar.style.width = "55%";
    await apiFetch("/api/files/upload", {
      method: "POST",
      body: formData
    });
    bar.style.width = "100%";
    pctText.textContent = "Done";
    showToast(`Uploaded ${file.name}`, "success");
    fetchFiles();
  } catch {
    pctText.textContent = "Failed";
  } finally {
    setTimeout(() => {
      wrap.classList.add("hidden");
      bar.style.width = "0%";
    }, 900);
  }
}

function initTools() {
  // Media buttons
  document.getElementById("media-prev").addEventListener("click", () => callMediaAPI("prev"));
  document.getElementById("media-play-pause").addEventListener("click", () => callMediaAPI("play_pause"));
  document.getElementById("media-next").addEventListener("click", () => callMediaAPI("next"));
  document.getElementById("vol-down").addEventListener("click", () => callMediaAPI("vol_down"));
  document.getElementById("vol-mute").addEventListener("click", () => callMediaAPI("mute"));
  document.getElementById("vol-up").addEventListener("click", () => callMediaAPI("vol_up"));

  // Volume slider (debounced)
  const volSlider = document.getElementById("volume-slider");
  volSlider.addEventListener("input", () => {
    const level = Number(volSlider.value);
    document.getElementById("volume-val").textContent = `${level}%`;
    clearTimeout(volumeDebounce);
    volumeDebounce = setTimeout(() => callMediaAPI("set_volume", level), 140);
  });

  // Brightness slider (debounced)
  const briSlider = document.getElementById("brightness-slider");
  briSlider.addEventListener("input", () => {
    const level = Number(briSlider.value);
    document.getElementById("brightness-val").textContent = `${level}%`;
    clearTimeout(brightnessDebounce);
    brightnessDebounce = setTimeout(async () => {
      try {
        await apiFetch("/api/brightness", {
          method: "POST",
          body: JSON.stringify({ level })
        });
      } catch {
        // toast already shown
      }
    }, 150);
  });

  // Two-way clipboard
  const clipArea = document.getElementById("clipboard-text");
  document.getElementById("btn-clip-pull").addEventListener("click", async () => {
    try {
      const data = await apiFetch("/api/clipboard");
      clipArea.value = data.text || "";
      showToast("Pulled laptop clipboard", "success");
    } catch {
      // toast handled
    }
  });

  document.getElementById("btn-clip-copy").addEventListener("click", () => {
    copyText(clipArea.value, "Clipboard text");
  });

  document.getElementById("btn-clip-push").addEventListener("click", async () => {
    try {
      await apiFetch("/api/clipboard", {
        method: "POST",
        body: JSON.stringify({ text: clipArea.value, auto_paste: false })
      });
      showToast("Sent to laptop clipboard", "success");
    } catch {
      // toast handled
    }
  });

  document.getElementById("btn-clip-paste").addEventListener("click", async () => {
    try {
      await apiFetch("/api/clipboard", {
        method: "POST",
        body: JSON.stringify({ text: clipArea.value, auto_paste: true })
      });
      showToast("Pushed & pasted on laptop", "success");
    } catch {
      // toast handled
    }
  });

  // File Transfer
  const fileInput = document.getElementById("file-upload-input");
  document.getElementById("btn-file-upload").addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files[0]) {
      uploadSelectedFile(fileInput.files[0]);
      fileInput.value = "";
    }
  });
  document.getElementById("btn-file-refresh").addEventListener("click", fetchFiles);
}

// --- Setup & Security Actions ---
function initSetup() {
  document.getElementById("btn-copy-mdns").addEventListener("click", () => {
    copyText(document.getElementById("setup-mdns-url").textContent, "mDNS URL");
  });
  document.getElementById("btn-copy-ip").addEventListener("click", () => {
    copyText(document.getElementById("wol-guide-ip").textContent, "LAN IP");
  });
  document.getElementById("btn-copy-mac").addEventListener("click", () => {
    copyText(document.getElementById("wol-guide-mac").textContent, "MAC address");
  });

  document.getElementById("btn-send-wol").addEventListener("click", async () => {
    try {
      const data = await apiFetch("/api/wol/send", { method: "POST" });
      showToast(data.message || "Wake-on-LAN packet sent", "success");
      vibrate(20);
    } catch {
      // toast handled
    }
  });

  // Cloud / Vercel Tunnel host URL
  const hostInput = document.getElementById("host-url-input");
  hostInput.value = localStorage.getItem(STORAGE_HOST) || "";

  document.getElementById("btn-save-host").addEventListener("click", () => {
    const val = hostInput.value.trim();
    if (val) {
      localStorage.setItem(STORAGE_HOST, val);
      showToast("Tunnel host saved. Reloading...", "success");
    } else {
      localStorage.removeItem(STORAGE_HOST);
      showToast("Switched to local host. Reloading...", "info");
    }
    setTimeout(() => window.location.reload(), 650);
  });

  document.getElementById("btn-clear-host").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_HOST);
    hostInput.value = "";
    showToast("Cleared tunnel host. Reloading...", "info");
    setTimeout(() => window.location.reload(), 650);
  });

  // Dashboard Security PIN
  document.getElementById("btn-set-server-pin").addEventListener("click", async () => {
    const pinInput = document.getElementById("server-pin-input");
    const newPin = pinInput.value.trim();
    if (newPin.length < 4) {
      showToast("PIN must be at least 4 characters", "warning");
      return;
    }
    try {
      const data = await apiFetch("/api/config", {
        method: "POST",
        body: JSON.stringify({ server_pin: newPin })
      });
      if (data.token) {
        setToken(data.token);
      }
      pinInput.value = "";
      pinRequired = true;
      updateAuthUI();
      disconnectInputWS();
      connectInputWS();
      showToast("Dashboard PIN enabled", "success");
    } catch {
      // toast handled
    }
  });

  document.getElementById("btn-remove-server-pin").addEventListener("click", async () => {
    const ok = await showConfirmModal(
      "Remove Security PIN",
      "Disable PIN protection so anyone on your LAN can access this bridge?",
      "Remove"
    );
    if (!ok) return;
    try {
      await apiFetch("/api/config", {
        method: "POST",
        body: JSON.stringify({ clear_server_pin: true })
      });
      setToken("");
      pinRequired = false;
      updateAuthUI();
      disconnectInputWS();
      connectInputWS();
      showToast("Security PIN removed", "success");
    } catch {
      // toast handled
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    try {
      await apiFetch("/api/auth/logout", { method: "POST", silent: true });
    } catch {
      // proceed with client sign out
    }
    setToken("");
    isAuthenticated = false;
    stopAllStreamsAndTimers();
    showAuthOverlay();
    showToast("Signed out", "info");
  });

  // Windows Unlock PIN
  document.getElementById("btn-save-pin").addEventListener("click", async () => {
    const input = document.getElementById("settings-pin");
    const pin = input.value;
    if (!pin) {
      showToast("Enter your Windows PIN first", "warning");
      return;
    }
    try {
      await apiFetch("/api/config", {
        method: "POST",
        body: JSON.stringify({ windows_unlock_pin: pin })
      });
      input.value = "";
      showToast("Windows unlock PIN saved", "success");
      fetchSystemInfo();
    } catch {
      // toast handled
    }
  });

  document.getElementById("btn-clear-pin").addEventListener("click", async () => {
    const ok = await showConfirmModal("Clear Windows PIN", "Remove the saved Windows unlock PIN?", "Clear");
    if (!ok) return;
    try {
      await apiFetch("/api/config", {
        method: "POST",
        body: JSON.stringify({ clear_unlock_pin: true })
      });
      showToast("Windows unlock PIN cleared", "success");
      fetchSystemInfo();
    } catch {
      // toast handled
    }
  });
}

// --- Power Buttons & Modals Wiring ---
function initPowerAndModals() {
  document.getElementById("btn-lock").addEventListener("click", () => callPowerAPI("lock"));
  document.getElementById("btn-wake-display").addEventListener("click", () => callPowerAPI("wake"));
  document.getElementById("btn-cancel-shutdown").addEventListener("click", () => callPowerAPI("cancel"));

  document.getElementById("btn-sleep").addEventListener("click", async () => {
    if (await showConfirmModal("Sleep Laptop", "Put your laptop into sleep mode?", "Sleep")) {
      callPowerAPI("sleep");
    }
  });

  document.getElementById("btn-restart").addEventListener("click", async () => {
    if (await showConfirmModal("Restart Laptop", "Restart Windows now? Unsaved work may be lost.", "Restart")) {
      callPowerAPI("restart");
    }
  });

  document.getElementById("btn-shutdown").addEventListener("click", async () => {
    if (await showConfirmModal("Shutdown Laptop", "Shut down Windows now? Unsaved work may be lost.", "Shutdown")) {
      callPowerAPI("shutdown");
    }
  });

  // Unlock modal
  const unlockModal = document.getElementById("unlock-modal");
  const pinInput = document.getElementById("pin-input");

  document.getElementById("btn-unlock").addEventListener("click", () => {
    if (systemInfo && systemInfo.has_saved_unlock_pin) {
      callPowerAPI("unlock");
    } else {
      unlockModal.classList.add("active");
      setTimeout(() => pinInput.focus(), 60);
    }
  });

  document.getElementById("btn-modal-cancel").addEventListener("click", () => {
    unlockModal.classList.remove("active");
    pinInput.value = "";
  });

  document.getElementById("btn-modal-unlock").addEventListener("click", () => {
    const pin = pinInput.value;
    if (!pin) {
      showToast("Enter your PIN", "warning");
      return;
    }
    unlockModal.classList.remove("active");
    pinInput.value = "";
    callPowerAPI("unlock", pin);
  });

  pinInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.getElementById("btn-modal-unlock").click();
  });

  // Confirm modal
  document.getElementById("btn-confirm-cancel").addEventListener("click", () => closeConfirmModal(false));
  document.getElementById("btn-confirm-ok").addEventListener("click", () => closeConfirmModal(true));

  // Auth overlay
  document.getElementById("btn-auth-submit").addEventListener("click", handleAuthLogin);
  document.getElementById("auth-pin-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleAuthLogin();
  });
}

// --- Service Worker Registration ---
function registerServiceWorker() {
  try {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        // ignore SW registration failure in unsupported contexts
      });
    }
  } catch {
    // ignore
  }
}

// --- Boot ---
window.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.addEventListener("click", () => switchTab(item.getAttribute("data-tab")));
  });

  initPowerAndModals();
  initTouchpad();
  initScreenMirror();
  initTools();
  initSetup();
  registerServiceWorker();

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && isAuthenticated) {
      if (activeTab === "tab-home") fetchTelemetry();
      if (!wsInput || wsInput.readyState !== WebSocket.OPEN) connectInputWS();
    }
  });

  checkAuthAndBoot();
});
