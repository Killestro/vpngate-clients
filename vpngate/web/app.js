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

  // ---------- toasts ----------

  function toast(title, body, kind) {
    const host = $("toasts");
    const node = el("div", `toast ${kind || ""}`);
    node.appendChild(el("div", "t", title));
    if (body) node.appendChild(el("div", "b", body));
    host.appendChild(node);
    setTimeout(() => node.remove(), 5200);
  }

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
    if (next === "settings") ensureSettings();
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

    const notice = data.notice || {};
    if (notice.id && notice.id !== lastNotice) {
      lastNotice = notice.id;
      if (notice.text) {
        const kind = notice.kind === "error" ? "error"
          : notice.kind === "warning" ? "warn"
            : notice.kind === "connected" ? "ok" : "";
        toast(kind === "ok" ? "Connected" : kind === "error" ? "Problem" : kind === "warn" ? "Heads up" : "VPnGate",
          notice.text, kind);
      }
    }
  }

  function renderDetails(status, data) {
    const list = $("details");
    const rows = [];
    const add = (key, value, mono) => rows.push([key, value || "-", mono]);
    add("Server", status.server ? status.server.endpoint : "-", true);
    add("Tunnel IP", status.adapter_ip, true);
    add("Public IP", status.egress_ip, true);
    add("Default route", status.default_route, false);
    add("Pre-connect IP", status.baseline_ip, true);
    add("Uptime", status.connected ? duration(status.uptime_seconds) : "-", false);
    add("Auto-failover", status.watching ? "Watching" : "Off", false);
    add("IPv6", status.ipv6_contained ? "Contained by firewall" : "Leaves via your ISP", false);
    add("Blacklisted", `${data.blacklist_size || 0} relay(s)`, false);
    add("Log file", data.log_path, true);
    list.replaceChildren(...rows.map(([key, value, mono]) => {
      const row = el("div");
      row.appendChild(el("dt", null, key));
      const dd = el("dd", mono ? "mono" : null, String(value));
      dd.title = String(value);
      row.appendChild(dd);
      return row;
    }));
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

    if (down.length > 1) {
      const downPath = path(down);
      const area = new Path2D(downPath);
      area.lineTo(width, height);
      area.lineTo(offset * stepX, height);
      area.closePath();
      const gradient = ctx.createLinearGradient(0, 0, 0, height);
      gradient.addColorStop(0, "rgba(76,154,255,0.34)");
      gradient.addColorStop(1, "rgba(76,154,255,0.02)");
      ctx.fillStyle = gradient;
      ctx.fill(area);
      ctx.strokeStyle = "#4c9aff";
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.stroke(downPath);
    }
    if (up.length > 1) {
      ctx.strokeStyle = "rgba(66,201,131,0.85)";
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
    }
    const hint = $("save-hint");
    hint.textContent = "Reverted to the saved values";
    hint.className = "savehint";
  });

  // ---------- relays ----------

  async function loadServers(refresh) {
    const empty = $("server-empty");
    empty.textContent = "Loading relays from the VPNGate feed...";
    empty.hidden = false;
    const sort = $("server-sort").value;
    const country = $("server-country").value;
    try {
      const result = await api(`/api/servers?sort=${encodeURIComponent(sort)}` +
        `&country=${encodeURIComponent(country)}&limit=400${refresh ? "&refresh=1" : ""}`);
      if (result.error) throw new Error(result.error);
      servers = result.servers || [];
      countries = result.countries || [];
      fillCountries();
      feedNote = `feed ${Math.round(result.age_seconds || 0)}s old · ${result.total || 0} matching`;
      renderServers();
      if (result.warnings && result.warnings.length) {
        toast("Feed warning", result.warnings[0], "warn");
      }
    } catch (err) {
      servers = [];
      empty.textContent = `Could not read the feed: ${err.message}`;
      empty.hidden = false;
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
  }

  function visibleServers() {
    const needle = $("server-search").value.trim().toLowerCase();
    if (!needle) return servers;
    return servers.filter((server) =>
      [server.country_short, server.country_long, server.ip, server.hostname, server.endpoint]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(needle)));
  }

  function renderServers() {
    const rows = $("server-rows");
    const list = visibleServers().slice(0, 250);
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
    list.forEach((server) => {
      const row = el("tr");
      const country = el("td");
      const wrap = el("div", "country");
      wrap.appendChild(el("span", "cc", server.country_short || "--"));
      wrap.appendChild(el("span", null, server.country_long || server.country_short || "Unknown"));
      country.appendChild(wrap);
      row.appendChild(country);
      row.appendChild(el("td", "endpoint", server.endpoint || server.ip));

      const [pingText, pingClass] = pingCell(server.latency_ms ?? server.ping);
      const ping = el("td", `num ${pingClass}`.trim(), pingText);
      ping.title = server.latency_ms ? "measured from this PC" : "VPNGate's historical average";
      row.appendChild(ping);

      row.appendChild(el("td", "num", `${server.speed_mbps ?? 0} Mbps`));
      row.appendChild(el("td", "num", String(server.sessions ?? "-")));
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
  $("server-sort").addEventListener("change", () => loadServers());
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
    power.disabled = true;
    if (status.connected || status.state === "connecting") {
      await action("/api/disconnect");
    } else {
      const settings = snapshot.settings || {};
      const preferred = settings.preferred_countries || [];
      await action("/api/connect", {
        country: preferred[0] || "",
        watch: settings.stay_connected !== false,
      });
    }
    await refresh();
  });

  $("stay-connected").addEventListener("change", async (event) => {
    await action("/api/settings", { patch: { stay_connected: event.target.checked } });
    await refresh();
  });

  $("copy-details").addEventListener("click", () => {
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
    if (!document.hidden) await refresh();
  }

  window.addEventListener("resize", drawGraph);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

  (async () => {
    // The page is only ready once it can talk to the app; the selftest waits
    // for this call, and so does the user's first paint.
    await refresh();
    api("/api/ready", {}).catch(() => {});
    setInterval(tick, 1200);
    if (page === "servers") loadServers();
  })();
})();
