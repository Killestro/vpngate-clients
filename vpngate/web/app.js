/* VPnGate desktop UI. Talks to the local control server; renders state. */
(() => {
  "use strict";

  const TOKEN = new URLSearchParams(location.search).get("t") || "";
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const PAGE_META = {
    overview: ["Overview", "Your connection at a glance"],
    servers: ["Relays", "Volunteer relays published by VPNGate"],
    settings: ["Settings", "How VPnGate connects and when it fails over"],
    diagnostics: ["Diagnostics", "Preflight, leak checks and the event log"],
  };

  let snapshot = null;
  let page = "overview";
  let servers = [];
  let countries = [];
  let feedNote = "";
  let settingsBuilt = false;
  let doctorRan = false;
  let dirty = new Set();
  let lastNotice = 0;
  let graphSeries = { down: [], up: [] };
  let sortKey = "score";
  let sortDir = "desc";
  let detailsVisible = false;
  let serversLoading = false;
  let lastServersLoad = 0;
  let lastCountriesLoad = 0;
  let updateInfo = null;
  let lastFastestId = 0;

  const DEFAULT_PRIMARY = "#42c983";
  const DEFAULT_SECONDARY = "#4c9aff";

  const SORT_DEFAULT_DIR = {
    country: "asc",
    endpoint: "asc",
    ping: "asc",
    speed: "desc",
    sessions: "asc",
    uptime: "desc",
    score: "desc",
  };

  try {
    detailsVisible = localStorage.getItem("vpngate.details") === "1";
  } catch (err) {
    detailsVisible = false;
  }

  // ---------- transport ----------

  async function api(path, body) {
    const options = {
      headers: { "X-VPNGate-Token": TOKEN, "Content-Type": "application/json" },
      cache: "no-store",
    };
    if (body !== undefined) {
      options.method = "POST";
      options.body = JSON.stringify(body || {});
    }
    const response = await fetch(path, options);
    const text = await response.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (err) {
      throw new Error("Unexpected response from the app");
    }
    if (!response.ok && !data.error) throw new Error(`Request failed (${response.status})`);
    return data;
  }

  async function action(path, body) {
    try {
      const result = await api(path, body);
      if (result.error) toast("Something went wrong", result.error, "error");
      else if (result.detail && result.ok === false) toast("Cannot do that", result.detail, "warn");
      return result;
    } catch (err) {
      toast("Something went wrong", err.message, "error");
      return { ok: false };
    }
  }

  // ---------- formatting ----------

  function splitRate(bps) {
    if (!isFinite(bps) || bps <= 0) return ["0.0", "kbit/s"];
    if (bps >= 1e6) return [(bps / 1e6).toFixed(1), "Mbit/s"];
    if (bps >= 1e3) return [(bps / 1e3).toFixed(1), "kbit/s"];
    return [bps.toFixed(0), "bit/s"];
  }

  function bytes(value) {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let index = 0;
    let number = value || 0;
    while (number >= 1024 && index < units.length - 1) {
      number /= 1024;
      index += 1;
    }
    return `${index === 0 ? number : number.toFixed(1)} ${units[index]}`;
  }

  function duration(seconds) {
    if (seconds === null || seconds === undefined) return "-";
    const total = Math.max(0, Math.round(seconds));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
    if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
    return `${s}s`;
  }

  function pingCell(value) {
    if (value === null || value === undefined) return ["-", ""];
    const ms = Math.round(value);
    return [`${ms} ms`, ms < 90 ? "fast" : ms > 220 ? "slow" : ""];
  }

  function uptimeLabel(seconds) {
    const total = Number(seconds) || 0;
    if (total <= 0) return "-";
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    if (days) return `${days}d ${hours}h`;
    if (hours) return `${hours}h`;
    return `${Math.max(1, Math.round(total / 60))}m`;
  }

  function clockTime(epoch) {
    if (!epoch) return "-";
    try {
      return new Date(epoch * 1000).toLocaleTimeString([], {
        hour: "2-digit", minute: "2-digit", second: "2-digit",
      });
    } catch (err) {
      return "-";
    }
  }

  // ---------- theme ----------

  function normaliseHex(value, fallback) {
    const text = String(value || "").trim();
    return /^#[0-9a-fA-F]{6}$/.test(text) ? text.toLowerCase() : fallback;
  }

  function hexParts(hex) {
    const value = normaliseHex(hex, DEFAULT_PRIMARY).slice(1);
    return [0, 2, 4].map((at) => parseInt(value.slice(at, at + 2), 16));
  }

  function scaleHex(hex, factor) {
    return `#${hexParts(hex).map((part) =>
      Math.max(0, Math.min(255, Math.round(part * factor)))
        .toString(16).padStart(2, "0")).join("")}`;
  }

  function rgbaOf(hex, alpha) {
    const [r, g, b] = hexParts(hex);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function isLight(hex) {
    const [r, g, b] = hexParts(hex).map((part) => part / 255);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.58;
  }

  function applyTheme(primary, secondary) {
    const p = normaliseHex(primary, DEFAULT_PRIMARY);
    const s = normaliseHex(secondary, DEFAULT_SECONDARY);
    const root = document.documentElement.style;
    root.setProperty("--primary", p);
    root.setProperty("--primary-strong", scaleHex(p, 0.82));
    root.setProperty("--primary-dark", scaleHex(p, 0.38));
    root.setProperty("--primary-soft", rgbaOf(p, 0.14));
    root.setProperty("--primary-line", rgbaOf(p, 0.42));
    root.setProperty("--primary-glow", rgbaOf(p, 0.16));
    root.setProperty("--on-primary", isLight(p) ? "#07150e" : "#ffffff");
    root.setProperty("--secondary", s);
    root.setProperty("--secondary-strong", scaleHex(s, 0.82));
    root.setProperty("--secondary-soft", rgbaOf(s, 0.14));
    root.setProperty("--secondary-line", rgbaOf(s, 0.4));
  }

  function previewTheme() {
    const primary = control("primary_color");
    const secondary = control("secondary_color");
    if (!primary && !secondary) return;
    applyTheme(
      primary ? primary.value : (snapshot && snapshot.settings.primary_color),
      secondary ? secondary.value : (snapshot && snapshot.settings.secondary_color),
    );
  }

  // ---------- flags ----------

  function setFlag(image, code) {
    const cc = String(code || "").trim().toLowerCase();
    if (!/^[a-z]{2}$/.test(cc)) {
      image.hidden = true;
      image.removeAttribute("src");
      return;
    }
    image.onerror = () => { image.hidden = true; };
    image.src = `flags/${cc}.png`;
    image.alt = "";
    image.hidden = false;
  }

  // ---------- toasts ----------

  function toast(title, body, kind) {
    const host = $("toasts");
    const node = el("div", `toast ${kind || ""}`);
    node.appendChild(el("div", "t", title));
    if (body) node.appendChild(el("div", "b", body));
    host.appendChild(node);
    setTimeout(() => node.remove(), 5200);
  }

  // ---------- modal ----------

  let modalResolver = null;

  function closeModal(result) {
    const host = $("modal");
    host.classList.remove("open");
    setTimeout(() => {
      host.hidden = true;
      const resolve = modalResolver;
      modalResolver = null;
      if (resolve) resolve(result);
    }, 150);
  }

  function ask(options) {
    const config = options || {};
    return new Promise((resolve) => {
      modalResolver = resolve;
      $("modal-title").textContent = config.title || "Are you sure?";
      $("modal-text").textContent = config.text || "";
      $("modal-ok").textContent = config.ok || "Continue";
      $("modal-cancel").textContent = config.cancel || "Cancel";
      const icon = $("modal-icon");
      icon.textContent = config.tone === "danger" ? "!" : "?";
      icon.className = `modal-icon ${config.tone || "warn"}`;
      const host = $("modal");
      host.hidden = false;
      requestAnimationFrame(() => host.classList.add("open"));
      setTimeout(() => $("modal-ok").focus(), 30);
    });
  }

  $("modal-ok").addEventListener("click", () => closeModal(true));
  $("modal-cancel").addEventListener("click", () => closeModal(false));
  $("modal").addEventListener("click", (event) => {
    if (event.target === $("modal")) closeModal(false);
  });
  document.addEventListener("keydown", (event) => {
    if ($("modal").hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeModal(false);
    }
  });

  // ---------- navigation ----------

  function go(next) {
    page = next;
    document.querySelectorAll(".nav-item").forEach((item) => {
      item.classList.toggle("active", item.dataset.page === next);
    });
    document.querySelectorAll(".page").forEach((section) => {
      section.classList.toggle("active", section.id === `page-${next}`);
    });
    const [title, sub] = PAGE_META[next] || PAGE_META.overview;
    $("page-title").textContent = title;
    $("page-sub").textContent = sub;
    if (next === "servers") loadServers();
    if (next === "overview" && !countries.length) loadCountries();
    if (next === "settings") {
      ensureSettings();
      renderUpdate(updateInfo || (snapshot && snapshot.update), Boolean(snapshot && snapshot.update_checking));
    }
    if (next === "diagnostics") {
      loadLog();
      // The page exists to answer "is this PC ready?"; check once on arrival.
      if (!doctorRan) {
        doctorRan = true;
        $("run-doctor").click();
      }
    }
  }

  document.querySelectorAll(".nav-item").forEach((item) => {
    item.addEventListener("click", () => go(item.dataset.page));
  });

  function setNavCollapsed(collapsed, persist) {
    $("app").classList.toggle("nav-collapsed", collapsed);
    const button = $("rail-toggle");
    button.setAttribute("aria-expanded", String(!collapsed));
    button.title = collapsed ? "Expand navigation" : "Collapse navigation";
    if (persist !== false) {
      try {
        localStorage.setItem("vpngate.nav", collapsed ? "1" : "0");
      } catch (err) {
        // Storage is optional; the panel still collapses for this session.
      }
    }
  }

  $("rail-toggle").addEventListener("click", () => {
    setNavCollapsed(!$("app").classList.contains("nav-collapsed"));
  });

  try {
    setNavCollapsed(localStorage.getItem("vpngate.nav") === "1", false);
  } catch (err) {
    setNavCollapsed(false, false);
  }

  // ---------- state render ----------

  function stateLabel(status) {
    const name = status.state || "disconnected";
    if (name === "connected") return ["Connected", "ok"];
    if (name === "verifying") return ["Verifying", "warn"];
    if (name === "connecting") return ["Connecting", "busy"];
    if (name === "disconnecting") return ["Disconnecting", "busy"];
    return ["Disconnected", "bad"];
  }

  function renderState(data) {
    const status = data.status || {};
    const traffic = data.traffic || {};
    const server = status.server || {};
    const settings = data.settings || {};
    const [label, tone] = stateLabel(status);

    $("pill").className = `pill ${tone}`;
    $("pill-text").textContent = label;
    setFlag($("pill-flag"), status.connected ? server.country : "");

    $("version").textContent = `v${data.version || ""}`;
    const chip = $("admin-chip");
    chip.textContent = data.admin ? "Administrator" : "Standard user";
    chip.className = `rail-chip${data.admin ? " admin" : ""}`;
    $("admin-chip").title = data.admin
      ? "Firewall and adapter changes need no prompt"
      : "Windows will ask once when IPv6 containment is applied";

    const hero = $("hero");
    hero.classList.toggle("on", status.state === "connected");
    hero.classList.toggle("connecting", status.state === "connecting");

    $("hero-state").textContent = label;
    const place = server.country_long || server.country || "";
    if (status.state === "connected") {
      $("hero-title").textContent = place || "Connected";
    } else if (status.state === "connecting") {
      $("hero-title").textContent = "Finding a relay";
    } else if (status.state === "disconnecting") {
      $("hero-title").textContent = "Closing the tunnel";
    } else {
      $("hero-title").textContent = "Not connected";
    }
    setFlag($("hero-flag"), status.state === "connected" ? server.country : "");

    const bits = [];
    if (server.endpoint) bits.push(server.endpoint);
    if (server.country && !place) bits.push(server.country);
    if (status.latency_ms) bits.push(`${Math.round(status.latency_ms)} ms`);
    if (status.verified) bits.push("verified from the OS");
    if (status.watching) bits.push("auto-failover on");
    $("hero-server").textContent = bits.length
      ? bits.join("  ·  ")
      : "Route this PC through a volunteer VPNGate relay.";

    $("fact-adapter").textContent = status.adapter_ip || "-";
    $("fact-egress").textContent = status.egress_ip || "-";
    const v6 = status.ipv6_contained ? "Contained" : "Not contained";
    $("fact-ipv6").textContent = v6;
    $("fact-ipv6").className = `fact-value ${status.ipv6_contained ? "" : "muted"}`;

    const busy = Boolean(data.op) || status.state === "connecting" || status.state === "disconnecting";
    const power = $("power");
    power.classList.toggle("on", status.connected && !busy);
    power.classList.toggle("busy", busy);
    power.disabled = busy;
    $("power-label").textContent = busy
      ? "Working"
      : status.connected
        ? "Disconnect"
        : "Connect";

    const stay = $("stay-connected");
    if (document.activeElement !== stay) stay.checked = settings.stay_connected !== false;

    // metrics
    const [downValue, downUnit] = splitRate(traffic.rx_bps || 0);
    const [upValue, upUnit] = splitRate(traffic.tx_bps || 0);
    $("stat-down").innerHTML = `${downValue}<small>${downUnit}</small>`;
    $("stat-up").innerHTML = `${upValue}<small>${upUnit}</small>`;
    $("stat-down-total").textContent = `${bytes(traffic.rx_total || 0)} this session`;
    $("stat-up-total").textContent = `${bytes(traffic.tx_total || 0)} this session`;
    $("stat-latency").innerHTML = status.latency_ms
      ? `${Math.round(status.latency_ms)}<small>ms</small>`
      : `-<small>ms</small>`;
    $("stat-latency-note").textContent = status.latency_ms
      ? "probed before connecting"
      : "measured on the physical path";
    $("stat-uptime").textContent = status.connected ? duration(status.uptime_seconds) : "-";
    $("stat-failovers").textContent = `${status.failovers || 0} failover(s)`;

    graphSeries = {
      down: traffic.rx_series || [],
      up: traffic.tx_series || [],
    };
    drawGraph();

    renderDetails(status, data);
    if (settingsBuilt) {
      if (!dirty.size) syncSettingsForm(settings);
      syncAutostart(Boolean(data.autostart));
    }
    $("feed-age").textContent = feedNote || "feed -";

    $("about-version").textContent = `v${data.version || ""}`;
    $("about-version-row").textContent = data.version || "-";
    syncHomeCountry(settings.home_country || "");
    syncAutoToggle(settings.auto_refresh_feed !== false);
    syncAutoSwitchFastest(settings.auto_switch_fastest === true);
    // Do not overwrite a live colour preview while the Settings form is dirty.
    if (!(page === "settings" && dirty.size)) {
      applyTheme(settings.primary_color, settings.secondary_color);
    }
    renderFastest(data.fastest);
    if (data.update && (updateInfo === null || data.update.checked_at > (updateInfo.checked_at || 0))) {
      updateInfo = data.update;
    }
    if (data.update || updateInfo) {
      renderUpdate(updateInfo, Boolean(data.update_checking));
    }

    const notice = data.notice || {};
    if (notice.id && notice.id !== lastNotice) {
      lastNotice = notice.id;
      if (notice.text) {
        const kind = notice.kind === "error" ? "error"
          : notice.kind === "warning" || notice.kind === "fallback" ? "warn"
            : notice.kind === "connected" || notice.kind === "switched" ? "ok"
              : notice.kind === "update" ? "ok" : "";
        const title = notice.kind === "connected" ? "Connected"
          : notice.kind === "switched" ? "Switched relay"
            : notice.kind === "fallback" ? "Country fallback"
              : notice.kind === "update" ? "Update available"
                : notice.kind === "error" ? "Problem"
                  : notice.kind === "warning" ? "Heads up" : "VPnGate";
        toast(title, notice.text, kind);
      }
    }
  }

  function syncAutoSwitchFastest(on) {
    const box = $("auto-switch-fastest");
    if (box && document.activeElement !== box) box.checked = on;
  }

  function renderFastest(info) {
    if (!info || !info.id || info.id === lastFastestId) return;
    lastFastestId = info.id;
    const note = $("fastest-note");
    note.textContent = info.detail || "";
    const tone = info.action === "switch" ? "switch"
      : info.action === "keep" ? "ok"
        : info.action === "error" ? "bad" : "";
    note.className = `fastest-note ${tone}`.trim();
  }

  function syncHomeCountry(wanted) {
    const select = $("home-country");
    const value = (wanted || "").toUpperCase();
    if (value && !Array.from(select.options).some((option) => option.value === value)) {
      const option = el("option", null, `${value} (no relays right now)`);
      option.value = value;
      select.appendChild(option);
    }
    if (document.activeElement !== select && select.value !== value) select.value = value;
  }

  const DETAIL_ROWS = [
    ["Server", (status) => (status.server ? status.server.endpoint : "-"), true, true],
    ["Tunnel IP", (status) => status.adapter_ip, true, true],
    ["Public IP", (status) => status.egress_ip, true, true],
    ["Default route", (status) => status.default_route, false, true],
    ["Pre-connect IP", (status) => status.baseline_ip, true, true],
    ["Uptime", (status) => (status.connected ? duration(status.uptime_seconds) : "-"), false, false],
    ["Auto-failover", (status) => (status.watching ? "Watching" : "Off"), false, false],
    ["IPv6", (status) => (status.ipv6_contained ? "Contained by firewall" : "Leaves via your ISP"), false, false],
    ["Blacklisted", (status, data) => `${data.blacklist_size || 0} relay(s)`, false, false],
    ["Log file", (status, data) => data.log_path, true, true],
  ];

  function renderDetails(status, data) {
    const list = $("details");
    list.classList.toggle("is-hidden", !detailsVisible);
    list.replaceChildren(...DETAIL_ROWS.map(([key, value, mono, sensitive]) => {
      const row = el("div");
      row.appendChild(el("dt", null, key));
      const masked = sensitive && !detailsVisible;
      const text = masked ? "Hidden" : String(value(status, data) || "-");
      const dd = el("dd", [mono ? "mono" : "", masked ? "masked" : ""].filter(Boolean).join(" "), text);
      dd.title = masked ? "Sensitive value hidden - use Show details" : String(text);
      row.appendChild(dd);
      return row;
    }));
    const toggle = $("details-toggle");
    toggle.textContent = detailsVisible ? "Hide details" : "Show details";
    toggle.setAttribute("aria-pressed", String(detailsVisible));
    toggle.classList.toggle("revealed", detailsVisible);
    $("details-hint").textContent = detailsVisible
      ? "Sensitive values are visible. Hide them again when you are done."
      : "Sensitive values are hidden. Show details when you need the IPs, route or log path.";
    $("copy-details").disabled = !detailsVisible;
  }

  // ---------- graph ----------

  function drawGraph() {
    const canvas = $("graph");
    if (!canvas || !canvas.isConnected) return;
    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 600;
    const height = canvas.clientHeight || 132;
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const down = graphSeries.down.length ? graphSeries.down : [0];
    const up = graphSeries.up.length ? graphSeries.up : [0];
    const peak = Math.max(...down, ...up, 1000);
    const points = Math.max(down.length, up.length, 60);
    const stepX = width / Math.max(1, points - 1);
    const scaleY = (value) => height - 8 - (value / peak) * (height - 22);

    ctx.strokeStyle = "rgba(255,255,255,0.055)";
    ctx.lineWidth = 1;
    for (let i = 1; i <= 3; i += 1) {
      const y = Math.round((height / 4) * i) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }

    const offset = points - down.length;
    const path = (series) => {
      const line = new Path2D();
      series.forEach((value, index) => {
        const x = (index + (points - series.length)) * stepX;
        const y = scaleY(value);
        if (index === 0) line.moveTo(x, y);
        else line.lineTo(x, y);
      });
      return line;
    };

    const styles = getComputedStyle(document.documentElement);
    const downColour = normaliseHex(styles.getPropertyValue("--primary"), DEFAULT_PRIMARY);
    const upColour = normaliseHex(styles.getPropertyValue("--secondary"), DEFAULT_SECONDARY);

    if (down.length > 1) {
      const downPath = path(down);
      const area = new Path2D(downPath);
      area.lineTo(width, height);
      area.lineTo(offset * stepX, height);
      area.closePath();
      const gradient = ctx.createLinearGradient(0, 0, 0, height);
      gradient.addColorStop(0, rgbaOf(downColour, 0.34));
      gradient.addColorStop(1, rgbaOf(downColour, 0.02));
      ctx.fillStyle = gradient;
      ctx.fill(area);
      ctx.strokeStyle = downColour;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.stroke(downPath);
    }
    if (up.length > 1) {
      ctx.strokeStyle = rgbaOf(upColour, 0.85);
      ctx.lineWidth = 1.6;
      ctx.stroke(path(up));
    }
    const lastDown = down[down.length - 1] || 0;
    const [value, unit] = splitRate(lastDown);
    $("graph-peak").textContent = `peak ${splitRate(peak).join(" ")} · now ${value} ${unit}`;
  }

  // ---------- settings ----------

  const SETTINGS_SPEC = [
    {
      title: "Appearance",
      hint: "The background stays dark. These two colours drive every highlight in the app.",
      rows: [
        { key: "primary_color", label: "Primary colour", hint: "Active navigation, buttons, connected states, switches and the download graph.", type: "color", presets: ["#42c983", "#2ec4b6", "#4c9aff", "#a78bfa", "#f0b429", "#f0625d"] },
        { key: "secondary_color", label: "Secondary colour", hint: "Upload graph, links and secondary accents.", type: "color", presets: ["#4c9aff", "#22d3ee", "#f0b429", "#f472b6", "#94a3b8"] },
      ],
    },
    {
      title: "Connection",
      hint: "What the app does when it connects and when Windows starts.",
      rows: [
        { key: "stay_connected", label: "Stay connected", hint: "Watch the tunnel and fail over to another relay when it drops.", type: "bool" },
        { key: "block_ipv6", label: "Contain IPv6 leaks", hint: "One Windows Firewall rule keeps IPv6 inside the tunnel. Needs Administrator once per session.", type: "bool" },
        { key: "__autostart", label: "Start with Windows", hint: "Launch VPnGate into the notification area when you sign in.", type: "bool" },
        { key: "nic_name", label: "Virtual adapter", hint: "The SoftEther client NIC used for the tunnel.", type: "text" },
      ],
    },
    {
      title: "Relay selection",
      hint: "Which relays are considered before pinging.",
      rows: [
        { key: "preferred_countries", label: "Preferred countries", hint: "Comma separated ISO codes, for example JP, KR. Empty means any country.", type: "list" },
        { key: "exclude_countries", label: "Never use", hint: "Comma separated ISO codes to skip.", type: "list" },
        { key: "min_speed_mbps", label: "Minimum speed", hint: "Relays slower than this (Mbps, from the feed) are dropped.", type: "number", step: "0.5" },
        { key: "max_sessions", label: "Maximum sessions", hint: "Skip crowded relays above this session count.", type: "number" },
        { key: "auto_switch_fastest", label: "Auto switch to fastest", hint: "While connected, periodically measure relays and move only when one is clearly faster.", type: "bool" },
        { key: "fastest_check_interval", label: "Fastest check every", hint: "Seconds between automatic fastest-relay checks (minimum 60).", type: "number" },
      ],
    },
    {
      title: "Failover",
      hint: "How patient the watchdog is before switching relay.",
      rows: [
        { key: "watchdog_interval", label: "Check every", hint: "Seconds between tunnel checks.", type: "number" },
        { key: "watchdog_failures", label: "Strikes before switching", hint: "Consecutive failed checks before a relay is dropped.", type: "number" },
        { key: "connect_attempts", label: "Relays to try", hint: "One-shot connects try this many relays before giving up.", type: "number" },
        { key: "blacklist_ttl", label: "Skip failed relay for", hint: "Seconds a failed relay stays out of the pool.", type: "number" },
      ],
    },
    {
      title: "Window and feed",
      hint: "What the X button does, how the relay list stays fresh, and update checks.",
      rows: [
        { key: "close_action", label: "Close button", hint: "Minimize to the notification area, or warn, disconnect and quit.", type: "select", options: [["tray", "Minimize to the notification area"], ["quit", "Quit and disconnect"]] },
        { key: "auto_refresh_feed", label: "Auto refresh relays", hint: "Reload the relay list on the Relays page without pressing Refresh feed.", type: "bool" },
        { key: "auto_refresh_interval", label: "Refresh every", hint: "Seconds between automatic relay list refreshes (the feed cache still decides when vpngate.net is asked).", type: "number" },
        { key: "check_updates", label: "Check for updates on startup", hint: "Ask GitHub once per launch and show a notice when a newer release exists.", type: "bool" },
        { key: "silent_notifications", label: "Silent notifications", hint: "Suppress every Windows toast (connect, switch, fallback, updates and errors). In-app messages still appear.", type: "bool" },
      ],
    },
    {
      title: "Advanced",
      hint: "Tuning for the feed, probing and the tunnel.",
      rows: [
        { key: "probe_timeout", label: "Probe timeout", hint: "Seconds per TCP probe.", type: "number", step: "0.1" },
        { key: "probe_attempts", label: "Probes per relay", hint: "The lowest latency wins.", type: "number" },
        { key: "probe_workers", label: "Probe workers", hint: "Concurrent probes. Stay polite to volunteer relays.", type: "number" },
        { key: "connect_timeout", label: "Connect timeout", hint: "Seconds to wait for the hub's DHCP lease.", type: "number" },
        { key: "feed_ttl", label: "Feed cache", hint: "Seconds a cached VPNGate feed stays fresh.", type: "number" },
        { key: "refetch_rounds", label: "Refetch rounds", hint: "Full feed refetches once every relay has been tried.", type: "number" },
        { key: "vpncmd_path", label: "vpncmd.exe", hint: "Leave empty to auto-detect the SoftEther client.", type: "text" },
      ],
    },
  ];

  function ensureSettings() {
    if (settingsBuilt || !snapshot) return;
    const host = $("settings-body");
    host.replaceChildren();
    SETTINGS_SPEC.forEach((group) => {
      const card = el("div", "card set-group");
      card.appendChild(el("h3", null, group.title));
      card.appendChild(el("p", "group-hint", group.hint));
      group.rows.forEach((spec) => card.appendChild(buildRow(spec)));
      host.appendChild(card);
    });
    settingsBuilt = true;
    syncSettingsForm(snapshot.settings || {});
    syncAutostart(Boolean(snapshot.autostart));
  }

  function buildRow(spec) {
    const row = el("div", "row");
    const left = el("div");
    left.appendChild(el("div", "label", spec.label));
    left.appendChild(el("div", "hint", spec.hint));
    const control = el("div", "control");

    if (spec.type === "bool") {
      const button = el("button", "switch");
      button.type = "button";
      button.setAttribute("role", "switch");
      button.dataset.key = spec.key;
      button.addEventListener("click", () => {
        const on = button.classList.toggle("on");
        button.setAttribute("aria-checked", String(on));
        markDirty(spec.key);
      });
      control.appendChild(button);
    } else if (spec.type === "select") {
      const select = document.createElement("select");
      select.dataset.key = spec.key;
      (spec.options || []).forEach(([value, label]) => {
        const option = el("option", null, label);
        option.value = value;
        select.appendChild(option);
      });
      select.addEventListener("change", () => markDirty(spec.key));
      control.appendChild(select);
    } else if (spec.type === "color") {
      const wrap = el("div", "color-field");
      const input = document.createElement("input");
      input.type = "color";
      input.dataset.key = spec.key;
      const value = el("span", "color-value");
      const sync = () => { value.textContent = String(input.value).toUpperCase(); };
      input.addEventListener("input", () => {
        sync();
        markDirty(spec.key);
        previewTheme();
      });
      wrap.appendChild(input);
      wrap.appendChild(value);
      (spec.presets || []).forEach((colour) => {
        const swatch = el("button", "swatch");
        swatch.type = "button";
        swatch.style.background = colour;
        swatch.title = colour;
        swatch.addEventListener("click", () => {
          input.value = colour;
          sync();
          markDirty(spec.key);
          previewTheme();
        });
        wrap.appendChild(swatch);
      });
      control.appendChild(wrap);
    } else {
      const input = document.createElement("input");
      input.type = spec.type === "number" ? "number" : "text";
      if (spec.step) input.step = spec.step;
      input.dataset.key = spec.key;
      input.addEventListener("input", () => markDirty(spec.key));
      control.appendChild(input);
    }
    row.appendChild(left);
    row.appendChild(control);
    return row;
  }

  function control(key) {
    return $("settings-form").querySelector(`[data-key="${key}"]`);
  }

  function syncSettingsForm(settings) {
    $("settings-form").querySelectorAll("[data-key]").forEach((node) => {
      const key = node.dataset.key;
      if (key === "__autostart") return;
      const value = settings[key];
      if (node.classList.contains("switch")) {
        const on = Boolean(value);
        node.classList.toggle("on", on);
        node.setAttribute("aria-checked", String(on));
      } else if (Array.isArray(value)) {
        node.value = value.join(", ");
      } else if (value === null || value === undefined) {
        node.value = "";
      } else {
        node.value = value;
      }
      if (node.type === "color") {
        const label = node.parentElement.querySelector(".color-value");
        if (label) label.textContent = String(node.value).toUpperCase();
      }
    });
  }

  function syncAutostart(enabled) {
    const node = control("__autostart");
    if (!node) return;
    node.classList.toggle("on", enabled);
    node.setAttribute("aria-checked", String(enabled));
  }

  function markDirty(key) {
    dirty.add(key);
    const hint = $("save-hint");
    hint.textContent = "Unsaved changes";
    hint.className = "savehint dirty";
  }

  function collectPatch() {
    const patch = {};
    dirty.forEach((key) => {
      const node = control(key);
      if (!node) return;
      if (node.classList.contains("switch")) {
        patch[key] = node.classList.contains("on");
      } else if (node.type === "number") {
        if (node.value !== "") patch[key] = Number(node.value);
      } else {
        patch[key] = node.value;
      }
    });
    return patch;
  }

  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const hint = $("save-hint");
    const patch = collectPatch();
    const autostartWanted = control("__autostart").classList.contains("on");
    if (Object.keys(patch).length) {
      const result = await action("/api/settings", { patch });
      if (!result.ok) {
        hint.textContent = result.detail || "Could not save";
        hint.className = "savehint";
        return;
      }
    }
    if (snapshot && autostartWanted !== Boolean(snapshot.autostart)) {
      await action("/api/autostart", { enabled: autostartWanted });
    }
    dirty.clear();
    hint.textContent = "Saved";
    hint.className = "savehint saved";
    setTimeout(() => {
      hint.textContent = "Changes apply to the next connection.";
      hint.className = "savehint";
    }, 2600);
    await refresh();
  });

  $("settings-reset").addEventListener("click", () => {
    dirty.clear();
    if (snapshot) {
      syncSettingsForm(snapshot.settings || {});
      syncAutostart(Boolean(snapshot.autostart));
      applyTheme(snapshot.settings.primary_color, snapshot.settings.secondary_color);
    }
    const hint = $("save-hint");
    hint.textContent = "Reverted to the saved values";
    hint.className = "savehint";
  });

  // ---------- relays ----------

  async function loadCountries() {
    lastCountriesLoad = Date.now();
    try {
      const result = await api("/api/countries");
      if (result.error) return;
      countries = result.countries || [];
      if (!countries.length) return;
      fillCountries();
      syncHomeCountry((snapshot && snapshot.settings && snapshot.settings.home_country) || "");
      feedNote = `feed ${Math.round(result.age_seconds || 0)}s old`;
      $("feed-age").textContent = feedNote;
    } catch (err) {
      // The feed retries on the next automatic refresh.
    }
  }

  async function loadServers(refresh) {
    if (serversLoading) return;
    serversLoading = true;
    const empty = $("server-empty");
    if (!servers.length) {
      empty.textContent = "Loading relays from the VPNGate feed...";
      empty.hidden = false;
    }
    const country = $("server-country").value;
    const refreshButton = $("refresh-feed");
    if (refresh) {
      refreshButton.classList.add("loading");
      refreshButton.disabled = true;
    }
    try {
      const result = await api(`/api/servers?limit=400&country=${encodeURIComponent(country)}` +
        `${refresh ? "&refresh=1" : ""}`);
      if (result.error) throw new Error(result.error);
      servers = result.servers || [];
      countries = result.countries || [];
      fillCountries();
      syncHomeCountry((snapshot && snapshot.settings && snapshot.settings.home_country) || "");
      feedNote = `feed ${Math.round(result.age_seconds || 0)}s old`;
      $("relay-count").textContent =
        `${Number(result.all_total || 0).toLocaleString()} relays · ` +
        `${Number(result.total || 0).toLocaleString()} matching`;
      $("feed-updated").textContent = `Updated ${clockTime(result.fetched_at)}`;
      renderServers();
      if (result.warnings && result.warnings.length) {
        toast("Feed warning", result.warnings[0], "warn");
      }
    } catch (err) {
      if (!servers.length) {
        empty.textContent = `Could not read the feed: ${err.message}`;
        empty.hidden = false;
      }
      $("feed-updated").textContent = "Update failed";
    } finally {
      serversLoading = false;
      lastServersLoad = Date.now();
      refreshButton.classList.remove("loading");
      refreshButton.disabled = false;
    }
  }

  function fillCountries() {
    const select = $("server-country");
    const current = select.value;
    const first = select.options[0];
    select.replaceChildren(first);
    countries.forEach((entry) => {
      const option = el("option", null, `${entry.name || entry.cc} (${entry.count})`);
      option.value = entry.cc;
      select.appendChild(option);
    });
    select.value = current;

    // The Overview picker lists the same countries, with a fast default.
    // Leave it alone while the user has it open.
    const home = $("home-country");
    if (document.activeElement === home) return;
    const wanted = home.value ||
      (snapshot && snapshot.settings && snapshot.settings.home_country) || "";
    const fastest = el("option", null, "Fastest (any country)");
    fastest.value = "";
    home.replaceChildren(fastest);
    countries.forEach((entry) => {
      const option = el("option", null, `${entry.name || entry.cc} (${entry.count})`);
      option.value = entry.cc;
      home.appendChild(option);
    });
    if (wanted && !Array.from(home.options).some((option) => option.value === wanted)) {
      const option = el("option", null, `${wanted} (no relays right now)`);
      option.value = wanted;
      home.appendChild(option);
    }
    if (wanted) home.value = wanted;
  }

  function visibleServers() {
    const needle = $("server-search").value.trim().toLowerCase();
    if (!needle) return servers;
    return servers.filter((server) =>
      [server.country_short, server.country_long, server.ip, server.hostname, server.endpoint]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(needle)));
  }

  function syncAutoToggle(on) {
    const button = $("auto-refresh");
    button.classList.toggle("on", on);
    button.setAttribute("aria-pressed", String(on));
    $("auto-refresh-label").textContent = on ? "Auto" : "Manual";
  }

  function updateSortHeaders() {
    document.querySelectorAll("#server-table th.sortable").forEach((th) => {
      const active = th.dataset.sort === sortKey;
      th.classList.toggle("sorted", active);
      th.classList.toggle("asc", active && sortDir === "asc");
      th.classList.toggle("desc", active && sortDir === "desc");
      th.setAttribute("aria-sort", active
        ? (sortDir === "asc" ? "ascending" : "descending")
        : "none");
    });
  }

  function sortValue(server, key) {
    if (key === "country") return String(server.country_long || server.country_short || "").toLowerCase();
    if (key === "endpoint") return String(server.endpoint || server.ip || "").toLowerCase();
    if (key === "ping") {
      const value = server.latency_ms !== null && server.latency_ms !== undefined
        ? server.latency_ms
        : server.ping;
      return value === null || value === undefined || !isFinite(value) ? Infinity : Number(value);
    }
    if (key === "speed") return Number(server.speed_mbps || 0);
    if (key === "sessions") return Number(server.sessions || 0);
    if (key === "uptime") return Number(server.uptime_s || 0);
    return Number(server.score || 0);
  }

  function compareValues(a, b) {
    if (typeof a === "string" || typeof b === "string") {
      return String(a).localeCompare(String(b), undefined, { sensitivity: "base" });
    }
    const badA = !isFinite(a);
    const badB = !isFinite(b);
    if (badA || badB) return badA === badB ? 0 : (badA ? 1 : -1);
    return a - b;
  }

  function sortedServers(list) {
    const copy = list.slice();
    copy.sort((a, b) => {
      const left = sortValue(a, sortKey);
      const right = sortValue(b, sortKey);
      const numeric = typeof left !== "string" && typeof right !== "string";
      const badLeft = numeric && !isFinite(left);
      const badRight = numeric && !isFinite(right);
      // Missing measurements (no ping yet) always sort last, either direction.
      if (badLeft || badRight) return badLeft === badRight ? 0 : (badLeft ? 1 : -1);
      const result = compareValues(left, right);
      return sortDir === "asc" ? result : -result;
    });
    return copy;
  }

  function renderServers() {
    const rows = $("server-rows");
    const list = sortedServers(visibleServers()).slice(0, 250);
    const empty = $("server-empty");
    rows.replaceChildren();
    if (!list.length) {
      empty.textContent = servers.length
        ? "No relay matches that search."
        : "No relay matches the current filters. Try another country or refresh the feed.";
      empty.hidden = false;
      $("feed-note").textContent = feedNote;
      return;
    }
    empty.hidden = true;
    const fragment = document.createDocumentFragment();
    list.forEach((server, index) => {
      const row = el("tr", "relay-row");
      row.style.setProperty("--i", String(Math.min(index, 18)));
      const country = el("td");
      const wrap = el("div", "country");
      const flag = el("img", "flag");
      flag.width = 20;
      flag.height = 14;
      flag.loading = "lazy";
      setFlag(flag, server.country_short);
      wrap.appendChild(flag);
      wrap.appendChild(el("span", null, server.country_long || server.country_short || "Unknown"));
      country.appendChild(wrap);
      country.title = `${server.country_long || "Unknown"} (${server.country_short || "??"})`;
      row.appendChild(country);
      const endpoint = el("td", "endpoint", server.endpoint || server.ip);
      endpoint.title = [server.hostname, server.operator].filter(Boolean).join(" · ") || server.ip;
      row.appendChild(endpoint);

      const [pingText, pingClass] = pingCell(server.latency_ms ?? server.ping);
      const ping = el("td", `num ${pingClass}`.trim(), pingText);
      ping.title = server.latency_ms ? "measured from this PC" : "VPNGate's historical average";
      row.appendChild(ping);

      row.appendChild(el("td", "num", `${server.speed_mbps ?? 0} Mbps`));
      const sessions = el("td", "num", String(server.sessions ?? "-"));
      sessions.title = server.total_users
        ? `${Number(server.total_users).toLocaleString()} total users`
        : "current sessions";
      row.appendChild(sessions);
      const uptime = el("td", "num", uptimeLabel(server.uptime_s));
      uptime.title = server.uptime_s ? duration(server.uptime_s) : "unknown";
      row.appendChild(uptime);
      row.appendChild(el("td", "num", Number(server.score || 0).toLocaleString()));

      const cell = el("td", "num");
      const button = el("button", "row-action", "Connect");
      button.type = "button";
      button.addEventListener("click", async () => {
        button.disabled = true;
        button.textContent = "Starting...";
        await action("/api/connect", { server: server.ip, watch: false });
        go("overview");
      });
      cell.appendChild(button);
      row.appendChild(cell);
      fragment.appendChild(row);
    });
    rows.appendChild(fragment);
    $("feed-note").textContent = `${feedNote} · showing ${list.length}`;
  }

  $("server-search").addEventListener("input", renderServers);
  $("server-country").addEventListener("change", () => loadServers());
  $("server-sort").addEventListener("change", () => {
    const presets = {
      score: ["score", "desc"],
      latency: ["ping", "asc"],
      speed: ["speed", "desc"],
      sessions: ["sessions", "asc"],
    };
    const [key, dir] = presets[$("server-sort").value] || ["score", "desc"];
    sortKey = key;
    sortDir = dir;
    updateSortHeaders();
    renderServers();
  });
  document.querySelectorAll("#server-table th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (key === sortKey) {
        sortDir = sortDir === "asc" ? "desc" : "asc";
      } else {
        sortKey = key;
        sortDir = SORT_DEFAULT_DIR[key] || "asc";
      }
      const preset = { score: "score", ping: "latency", speed: "speed", sessions: "sessions" }[sortKey];
      if (preset) $("server-sort").value = preset;
      updateSortHeaders();
      renderServers();
    });
  });
  $("auto-refresh").addEventListener("click", async () => {
    const on = !$("auto-refresh").classList.contains("on");
    const result = await action("/api/settings", { patch: { auto_refresh_feed: on } });
    if (result.ok === false) return;
    if (snapshot && snapshot.settings) snapshot.settings.auto_refresh_feed = on;
    syncAutoToggle(on);
    const seconds = (snapshot && snapshot.settings && snapshot.settings.auto_refresh_interval) || 60;
    toast(on ? "Auto refresh on" : "Auto refresh off",
      on ? `The relay list refreshes every ${seconds}s.` : "Use Refresh feed to update the list now.",
      on ? "ok" : "");
  });
  $("refresh-feed").addEventListener("click", () => loadServers(true));
  $("ping-all").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    const label = button.textContent;
    button.textContent = "Measuring...";
    try {
      const result = await api("/api/ping", {
        country: $("server-country").value,
        top: 30,
      });
      if (result.ok) {
        const measured = new Map((result.servers || []).map((s) => [s.ip, s.latency_ms]));
        servers = servers.map((server) =>
          measured.has(server.ip) ? { ...server, latency_ms: measured.get(server.ip) } : server);
        renderServers();
        toast("Ping finished", `${result.reachable} of ${result.probed} relays answered.`, "ok");
      } else {
        toast("Ping failed", result.detail || result.error || "No relay answered.", "warn");
      }
    } catch (err) {
      toast("Ping failed", err.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  });

  $("home-country").addEventListener("change", async (event) => {
    const code = event.target.value;
    const result = await action("/api/settings", { patch: { home_country: code } });
    if (result.ok === false) return;
    if (snapshot && snapshot.settings) snapshot.settings.home_country = code;
    const entry = countries.find((item) => item.cc === code) || {};
    const place = entry.name || code;
    toast(code ? "Country saved" : "Fastest relay saved",
      code
        ? `Automatic connects and failover stay in ${place} when a relay is available there.`
        : "Automatic connects use the fastest relay in any country.",
      "ok");
  });

  $("details-toggle").addEventListener("click", () => {
    detailsVisible = !detailsVisible;
    try {
      localStorage.setItem("vpngate.details", detailsVisible ? "1" : "0");
    } catch (err) {
      // A locked-down WebView may refuse storage; the toggle still works.
    }
    if (snapshot) renderDetails(snapshot.status || {}, snapshot);
  });

  // ---------- about ----------

  function renderUpdate(update, checking) {
    const badge = $("update-badge");
    const note = $("update-note");
    const open = $("open-update");
    if (checking) {
      badge.textContent = "Checking...";
      badge.className = "update-badge busy";
      open.hidden = true;
      return;
    }
    if (!update) {
      badge.textContent = "Not checked";
      badge.className = "update-badge";
      note.textContent = "";
      open.hidden = true;
      return;
    }
    if (update.error && !update.available) {
      badge.textContent = update.ok ? "No release yet" : "Check failed";
      badge.className = "update-badge warn";
      note.textContent = update.error;
      open.hidden = true;
      return;
    }
    if (update.available) {
      badge.textContent = `v${update.latest} available`;
      badge.className = "update-badge new";
      const published = update.published_at
        ? ` Published ${new Date(update.published_at).toLocaleDateString()}.`
        : "";
      note.textContent = `You have v${update.current}.${published}`;
      open.hidden = false;
    } else {
      badge.textContent = "Up to date";
      badge.className = "update-badge ok";
      note.textContent = `You have the latest release (v${update.current}).`;
      open.hidden = true;
    }
  }

  $("check-update").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "Checking...";
    renderUpdate(null, true);
    try {
      const result = await api("/api/update", {});
      updateInfo = result;
      renderUpdate(result, false);
      if (result.available) toast("Update available", `VPnGate ${result.latest} is ready to download.`, "ok");
      else if (result.error) toast("Update check", result.error, "warn");
      else toast("You are up to date", `VPnGate ${result.current} is the latest release.`, "ok");
    } catch (err) {
      renderUpdate({ error: err.message, available: false, current: (snapshot && snapshot.version) || "" }, false);
    } finally {
      button.disabled = false;
      button.textContent = "Check for updates";
    }
  });

  $("open-update").addEventListener("click", () => action("/api/open-update", {}));
  $("open-repo").addEventListener("click", () => action("/api/open-url", {
    url: "https://github.com/Killestro/vpngate-windows",
  }));
  $("open-vpngate").addEventListener("click", () => action("/api/open-url", {
    url: "https://www.vpngate.net/",
  }));

  $("quit-app").addEventListener("click", async () => {
    const quit = await ask({
      title: "Quit VPnGate and disconnect?",
      text: "The tunnel is torn down first: SoftEther disconnects, the IPv4 default route is restored and any IPv6 change VPnGate made is reversed. Your normal internet connection keeps working.",
      ok: "Quit and disconnect",
      tone: "danger",
    });
    if (!quit) return;
    await action("/api/quit", { confirm: true });
  });

  // ---------- diagnostics ----------

  $("run-doctor").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "Checking...";
    try {
      const result = await api("/api/doctor");
      renderDoctor(result.checks || []);
    } catch (err) {
      toast("Checks failed", err.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "Run checks";
    }
  });

  function renderDoctor(checks) {
    const host = $("doctor-list");
    if (!checks.length) {
      host.replaceChildren(el("p", "muted", "Nothing checked yet."));
      return;
    }
    host.replaceChildren(...checks.map((check) => {
      const row = el("div", `check ${check.ok ? "ok" : check.fatal ? "fail" : "warn"}`);
      row.appendChild(el("span", "dot"));
      const text = el("div");
      text.appendChild(el("div", "name", check.name));
      text.appendChild(el("div", "detail", check.detail));
      row.appendChild(text);
      return row;
    }));
  }

  $("run-leak").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "Running...";
    try {
      const report = await api("/api/leak");
      renderLeak(report);
    } catch (err) {
      toast("Leak check failed", err.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "Run";
    }
  });

  function renderLeak(report) {
    const host = $("leak-body");
    if (!report.connected) {
      host.replaceChildren(el("p", "muted", "Connect first: the check needs a live tunnel to test."));
      return;
    }
    const cells = [
      ["DNS", report.dns_leak ? "Leaking" : "Tunnel resolver", report.dns_leak ? "bad" : "ok"],
      ["IPv6", report.ipv6_leak ? "Leaking" : "Inside the tunnel", report.ipv6_leak ? "bad" : "ok"],
      ["Default route", report.default_route || "unknown", ""],
      ["Resolvers", (report.vpn_dns || []).join(", ") || "none pushed", ""],
    ];
    const grid = el("div", "leak-grid");
    cells.forEach(([key, value, tone]) => {
      const cell = el("div", "leak-cell");
      cell.appendChild(el("div", "k", key));
      cell.appendChild(el("div", `v ${tone}`.trim(), value));
      grid.appendChild(cell);
    });
    host.replaceChildren(grid);
    if (!report.ok) {
      toast("Leaks found", "IPv6 or DNS is bypassing the tunnel; the report above says which.", "warn");
    }
  }

  async function loadLog() {
    try {
      const result = await api("/api/logs?lines=200");
      renderLog(result.lines || []);
    } catch (err) {
      renderLog([`could not read the log: ${err.message}`]);
    }
  }

  function renderLog(lines) {
    const host = $("log");
    host.replaceChildren(...lines.map((line) => {
      let cls = "";
      if (/\bWARN\b/.test(line)) cls = "warn";
      if (/\bERROR\b/.test(line)) cls = "err";
      const row = el("div", cls, line);
      return row;
    }));
    host.scrollTop = host.scrollHeight;
  }

  $("refresh-log").addEventListener("click", loadLog);
  $("copy-log").addEventListener("click", () => copyText($("log").innerText, "Log copied"));
  $("open-log-folder").addEventListener("click", () => action("/api/open", { what: "log" }));

  $("ipv6-block").addEventListener("click", async () => {
    const note = $("ipv6-state");
    note.textContent = "Applying the firewall rule...";
    note.className = "inline-note";
    const result = await action("/api/ipv6", { block: true });
    note.textContent = result.detail || (result.ok ? "IPv6 contained" : "Could not contain IPv6");
    note.className = `inline-note ${result.ok ? "ok" : "bad"}`;
    await refresh();
  });

  $("ipv6-unblock").addEventListener("click", async () => {
    const note = $("ipv6-state");
    note.textContent = "Removing the firewall rule...";
    note.className = "inline-note";
    const result = await action("/api/ipv6", { block: false });
    note.textContent = result.detail || (result.ok ? "IPv6 restored" : "Could not restore IPv6");
    note.className = `inline-note ${result.ok ? "ok" : "bad"}`;
    await refresh();
  });

  // ---------- actions ----------

  $("power").addEventListener("click", async () => {
    if (!snapshot) return;
    const status = snapshot.status || {};
    const power = $("power");
    if (status.connected || status.state === "connecting") {
      const leave = await ask({
        title: "Disconnect from the relay?",
        text: "VPnGate stops the watchdog, disconnects the tunnel, restores your IPv4 default route and reverses any IPv6 change it made. Browsing goes back to your ISP.",
        ok: "Disconnect",
        tone: "warn",
      });
      if (!leave) return;
    }
    power.disabled = true;
    if (status.connected || status.state === "connecting") {
      await action("/api/disconnect");
    } else {
      const settings = snapshot.settings || {};
      await action("/api/connect", {
        country: settings.home_country || "",
        watch: settings.stay_connected !== false,
      });
    }
    await refresh();
  });

  $("stay-connected").addEventListener("change", async (event) => {
    await action("/api/settings", { patch: { stay_connected: event.target.checked } });
    await refresh();
  });

  $("auto-switch-fastest").addEventListener("change", async (event) => {
    const result = await action("/api/settings", {
      patch: { auto_switch_fastest: event.target.checked },
    });
    if (result.ok === false) {
      event.target.checked = !event.target.checked;
      return;
    }
    if (snapshot && snapshot.settings) snapshot.settings.auto_switch_fastest = event.target.checked;
    const note = $("fastest-note");
    note.textContent = event.target.checked
      ? "Automatic: relays are measured periodically and VPnGate moves only when one is clearly faster."
      : "Automatic fastest checks are off. The button still checks on demand.";
    note.className = "fastest-note";
  });

  $("fastest-refresh").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const note = $("fastest-note");
    button.disabled = true;
    button.classList.add("loading");
    note.textContent = "Refreshing the feed and measuring the fastest relays ...";
    note.className = "fastest-note switch";
    try {
      const result = await api("/api/fastest", {});
      if (result.error) throw new Error(result.error);
      if (result.fastest) {
        renderFastest(result.fastest);
      } else {
        note.textContent = result.detail || "Fastest check finished.";
        note.className = `fastest-note ${result.ok === false ? "bad" : ""}`.trim();
      }
      await refresh();
    } catch (err) {
      note.textContent = `Fastest check failed: ${err.message}`;
      note.className = "fastest-note bad";
    } finally {
      button.disabled = false;
      button.classList.remove("loading");
    }
  });

  $("copy-details").addEventListener("click", () => {
    if (!detailsVisible) {
      toast("Details are hidden", "Use Show details first - Copy never exposes masked values.", "warn");
      return;
    }
    const status = (snapshot && snapshot.status) || {};
    const lines = [
      `state: ${status.state}`,
      `server: ${status.server ? status.server.endpoint : "-"}`,
      `adapter: ${status.adapter_ip || "-"}`,
      `egress: ${status.egress_ip || "-"}`,
      `route: ${status.default_route || "-"}`,
      `ipv6 contained: ${status.ipv6_contained}`,
    ];
    copyText(lines.join("\n"), "Details copied");
  });

  function copyText(text, message) {
    const done = () => toast("Copied", message, "ok");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallback());
    } else {
      fallback();
    }
    function fallback() {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand("copy");
        done();
      } catch (err) {
        toast("Copy failed", "Select the text and copy manually.", "warn");
      }
      area.remove();
    }
  }

  // ---------- polling ----------

  async function refresh() {
    try {
      const data = await api("/api/state");
      snapshot = data;
      renderState(data);
    } catch (err) {
      $("pill").className = "pill bad";
      $("pill-text").textContent = "Disconnected";
    }
  }

  async function tick() {
    if (document.hidden) return;
    await refresh();
    if (page === "servers" && snapshot) {
      const settings = snapshot.settings || {};
      const interval = Math.max(15, Number(settings.auto_refresh_interval || 60)) * 1000;
      if (settings.auto_refresh_feed !== false && Date.now() - lastServersLoad >= interval) {
        loadServers(false);
      }
    }
    // The feed warms in the background; pick its countries up when ready.
    if (!countries.length && Date.now() - lastCountriesLoad > 20000) {
      loadCountries();
    }
  }

  window.addEventListener("resize", drawGraph);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

  (async () => {
    // The page is only ready once it can talk to the app; the selftest waits
    // for this call, and so does the user's first paint.
    await refresh();
    api("/api/ready", {}).catch(() => {});
    updateSortHeaders();
    syncAutoToggle(true);
    applyTheme(
      snapshot && snapshot.settings && snapshot.settings.primary_color,
      snapshot && snapshot.settings && snapshot.settings.secondary_color,
    );
    loadCountries();
    setInterval(tick, 1200);
    if (page === "servers") loadServers();
  })();
})();
