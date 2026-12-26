"use strict";

const MAX_ROWS = 2000;
let since = 0, paused = false, rows = [], selected = null, proto = "idle", lastAnalysis = null;
let selectedBindIp = "0.0.0.0", selectedDeviceInstance = null, baselineSnapshot = null, toastTimer = null;
const $ = id => document.getElementById(id);
const tbody = document.querySelector("#frames tbody");

function showToast(msg, kind = "") {
  const t = $("toast");
  if (!t) return;
  t.textContent = msg;
  t.className = "toast" + (kind ? " " + kind : "");
  t.hidden = false;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3500);
}

function isSafeMode() {
  return Boolean($("safe-mode") && $("safe-mode").checked);
}

function isMstpBrowser() {
  return Boolean($("exp-transport") && $("exp-transport").value === "mstp");
}

function applySafeMode() {
  const safe = isSafeMode();
  for (const id of ["insp-write-btn", "insp-rel-btn", "insp-oos-btn", "btn-write", "btn-whois"]) {
    const b = $(id);
    if (!b) continue;
    if (safe) b.disabled = true;
    else if (id === "btn-write" || id === "btn-whois") b.disabled = false;
  }
  if (!safe && inspectedObj) {
    const writable = ["analog-output", "analog-value", "binary-output", "binary-value", "multi-state-value"].includes(inspectedObj.type_name);
    if ($("insp-oos-btn")) $("insp-oos-btn").disabled = false;
    if ($("insp-write-btn")) $("insp-write-btn").disabled = !writable && !inspectedObj.out_of_service;
    if ($("insp-rel-btn")) $("insp-rel-btn").disabled = !writable;
  }
  for (const b of document.querySelectorAll(".prio-slot button, #points button")) {
    b.disabled = safe;
  }
}

function confirmLifeSafety(prio, msg) {
  if (prio !== 1 && prio !== 2) return Promise.resolve(true);
  const dlg = $("confirm-dlg");
  if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(true);
  $("confirm-dlg-msg").textContent = msg;
  return new Promise(resolve => {
    const ok = $("confirm-ok"), cancel = $("confirm-cancel");
    const done = val => {
      ok.removeEventListener("click", onOk);
      cancel.removeEventListener("click", onCancel);
      dlg.removeEventListener("cancel", onCancel);
      if (dlg.open) dlg.close();
      resolve(val);
    };
    const onOk = () => done(true);
    const onCancel = () => done(false);
    ok.addEventListener("click", onOk);
    cancel.addEventListener("click", onCancel);
    dlg.addEventListener("cancel", onCancel);
    dlg.showModal();
  });
}

function loadRecentTargets() {
  try {
    const list = JSON.parse(localStorage.getItem("bacnet-recent-targets") || "[]");
    const dl = $("recent-targets");
    if (!dl) return;
    dl.replaceChildren();
    for (const v of list.slice(0, 12)) {
      const opt = document.createElement("option");
      opt.value = String(v);
      dl.append(opt);
    }
  } catch {}
}

function saveRecentTarget(val) {
  const s = String(val || "").trim();
  if (!s) return;
  try {
    const prev = JSON.parse(localStorage.getItem("bacnet-recent-targets") || "[]");
    const next = [s, ...prev.filter(x => x !== s)].slice(0, 12);
    localStorage.setItem("bacnet-recent-targets", JSON.stringify(next));
    loadRecentTargets();
  } catch {}
}

function loadWatchlist() {
  try {
    const saved = JSON.parse(localStorage.getItem("bacnet-watchlist") || "[]");
    if (Array.isArray(saved)) watchlist = saved;
  } catch {}
}

function saveWatchlist() {
  try {
    localStorage.setItem("bacnet-watchlist", JSON.stringify(watchlist));
  } catch {}
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

// --- Theme toggle (follows system by default, two-state comfort override) ---
const metaScheme = document.querySelector('meta[name="color-scheme"]');
function currentRenderedScheme() {
  if (metaScheme.content === "dark" || metaScheme.content === "light") return metaScheme.content;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
$("theme-toggle").onclick = () => {
  const sys = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  const target = currentRenderedScheme() === "dark" ? "light" : "dark";
  try {
    if (target === sys) {
      localStorage.removeItem("color-scheme");
      metaScheme.content = "light dark";
    } else {
      localStorage.setItem("color-scheme", target);
      metaScheme.content = target;
    }
  } catch {
    metaScheme.content = target === sys ? "light dark" : target;
  }
};

// --- Dialog light-dismiss fallback for browsers without closedby ---
if (!("closedBy" in HTMLDialogElement.prototype)) {
  const outside = (e, d) => {
    const r = d.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for (const d of document.querySelectorAll('dialog[closedby="any"]')) {
    let downOut = false;
    d.addEventListener("pointerdown", e => { downOut = outside(e, d); });
    d.addEventListener("pointerup", e => { if (downOut && outside(e, d)) d.close(); });
  }
}

// --- Sidebar view switching ---
for (const btn of document.querySelectorAll(".nav-btn[data-view]")) {
  btn.onclick = () => {
    for (const b of document.querySelectorAll(".nav-btn")) b.removeAttribute("aria-current");
    btn.setAttribute("aria-current", "page");
    const v = btn.dataset.view;
    for (const sec of document.querySelectorAll(".view")) sec.hidden = sec.id !== "view-" + v;
    if (v === "tools") { loadDoctor(); loadSerialPorts(); }
  };
}

function setStatus(text, err) {
  const s = $("status");
  s.textContent = text;
  s.className = err ? "status-pill err" : "status-pill";
}

// State-changing requests carry a per-run token that other web sites cannot read.
let apiToken = null;
async function apiFetch(url, options) {
  const send = async () => {
    if (!apiToken) apiToken = (await (await fetch("/api/token")).json()).token;
    return fetch(url, { ...options, headers: { ...options.headers, "X-BACnet-Token": apiToken } });
  };
  let res = await send();
  if (res.status === 403) {
    const err = (await res.clone().json()).error || "";
    if (err.includes("X-BACnet-Token")) { apiToken = null; res = await send(); } // server was restarted
  }
  return res;
}

async function postJson(url, body) {
  const res = await apiFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return await res.json();
}

// --- Quick traffic filter chips ---
let activeChip = "all";
for (const c of document.querySelectorAll(".chip")) {
  c.onclick = () => {
    for (const x of document.querySelectorAll(".chip")) x.classList.remove("active");
    c.classList.add("active");
    activeChip = c.dataset.chip;
    $("only-bad").checked = activeChip === "errors";
    rebuildFrames();
  };
}

// --- Live Monitor ---
function matches(f) {
  if ($("hide-quiet").checked && proto === "mstp" && f.type_id <= 1 && f.ok) return false;
  if ($("only-bad").checked && f.ok && !f.error_flag && !/error|reject|abort/i.test(f.info)) return false;
  if (activeChip === "rw" && !/ReadProperty|WriteProperty/i.test(f.service || f.info)) return false;
  if (activeChip === "disc" && !/Who-Is|I-Am/i.test(f.service || f.info)) return false;
  const addr = $("mac").value.trim().toLowerCase();
  if (addr !== "") {
    const s = String(f.src).toLowerCase(), d = String(f.dst).toLowerCase(), o = String(f.orig || "").toLowerCase();
    if (proto === "mstp") {
      if (String(f.src) !== addr && String(f.dst) !== addr) return false;
    } else if (!s.includes(addr) && !d.includes(addr) && !o.includes(addr)) return false;
  }
  const t = $("text").value.trim().toLowerCase();
  if (t && !(f.info + " " + f.type + " " + (f.service || "")).toLowerCase().includes(t)) return false;
  return true;
}

function rowFor(f) {
  const tr = el("tr");
  const bad = !f.ok, warn = Boolean(f.error_flag) || /error|reject|abort/i.test(f.info);
  const isQuiet = proto === "mstp" && f.type_id <= 1;
  if (bad) tr.className = "bad"; else if (warn) tr.className = "warn"; else if (isQuiet) tr.className = "quiet";
  const hdrOk = f.header_crc_ok !== false;
  const dstTxt = (proto === "mstp" && f.dst === 255) ? "bcast" : f.dst;
  tr.append(
    el("td", "", f.seq),
    el("td", "", f.t.toFixed(4)),
    el("td", "", hdrOk ? f.src : "?"),
    el("td", "", hdrOk ? dstTxt : "?"),
    el("td", "", f.type),
    el("td", "info", f.info)
  );
  tr.onclick = () => selectFrame(f, tr);
  tr._f = f;
  return tr;
}

function selectFrame(f, tr) {
  if (selected) selected.classList.remove("sel");
  selected = tr; tr.classList.add("sel");
  const d = $("detail"); d.replaceChildren();
  const dl = el("dl");
  const add = (k, v) => { if (v === null || v === undefined || v === "") return; dl.append(el("dt", "", k), el("dd", "", String(v))); };
  add("Type", f.type + " (" + f.type_id + ")");
  add("Source", f.src);
  if (f.orig) add("Originating", f.orig);
  add("Destination", (proto === "mstp" && f.dst === 255) ? "255 (broadcast)" : f.dst);
  add("Data length", f.len);
  if (proto === "mstp") {
    add("Header CRC", f.header_crc_ok ? "ok" : "BAD");
    add("Data CRC", f.len ? (f.data_crc_ok ? "ok" : "BAD") : "n/a");
  } else {
    add("BVLC valid", f.ok ? "ok" : "MALFORMED");
  }
  add("Service", f.service); add("Invoke ID", f.invoke_id); add("Device instance", f.device_instance); add("Vendor ID", f.vendor_id);
  if (f.npdu) { add("NPDU control", "0x" + f.npdu.control.toString(16).padStart(2, "0")); add("Expecting reply", f.npdu.expecting_reply); add("Dest net", f.npdu.dnet); add("Source net", f.npdu.snet); }
  if (f.apdu) add("APDU", f.apdu.pdu + (f.apdu.segmented ? " (segmented)" : ""));
  add("Decoded", f.info);
  d.append(dl, el("div", "", "Raw bytes (" + f.hex.length / 2 + ")"), el("div", "", f.hex.replace(/(..)/g, "$1 ").trim()));
  d.lastChild.id = "hex";
}

// The stream and a refill can both deliver a frame, so `lastSeq` keeps each one to a single row.
let lastSeq = 0;
function renderFrames(newFrames) {
  const stick = $("scroller").scrollHeight - $("scroller").scrollTop - $("scroller").clientHeight < 40;
  for (const f of newFrames) {
    if (f.seq <= lastSeq) continue;
    lastSeq = f.seq;
    if (matches(f)) { rows.push(f); tbody.append(rowFor(f)); }
  }
  while (tbody.rows.length > MAX_ROWS) { tbody.deleteRow(0); rows.shift(); }
  $("shown").textContent = tbody.rows.length + " rows";
  if (stick) $("scroller").scrollTop = $("scroller").scrollHeight;
}

function clearFrames() { tbody.replaceChildren(); rows = []; selected = null; $("shown").textContent = ""; }
let refillId = 0, held = null;
async function refillFrames(from) { // frames that stream in meanwhile are held, so rows stay in order
  const mine = ++refillId;
  since = lastSeq = from;
  held = held || [];
  let got = [];
  try { got = (await (await fetch(`/api/frames?since=${from}&limit=${MAX_ROWS}`)).json()).frames; }
  catch { setStatus("UI cannot reach server", true); }
  if (mine !== refillId) return;
  const late = held;
  held = null;
  renderFrames(got);
  renderFrames(late);
  since = Math.max(since, lastSeq);
}
function rebuildFrames() { clearFrames(); refillFrames(Math.max(0, since - MAX_ROWS)); }
["hide-quiet", "only-bad", "mac", "text"].forEach(id => $(id).addEventListener("input", rebuildFrames));
$("pause").onclick = () => { paused = !paused; $("pause").textContent = paused ? "Resume" : "Pause"; if (!paused) refillFrames(lastSeq); };
$("clear").onclick = clearFrames;

let busy = false;
async function poll() {
  if (busy || paused || held) return;
  busy = true;
  try {
    const url = "/api/frames?since=" + since + "&limit=2000" + ($("hide-quiet").checked ? "&hide_quiet=1" : "");
    const r = await (await fetch(url)).json();
    since = r.last;
    renderFrames(r.frames);
  } catch { setStatus("UI cannot reach server", true); }
  busy = false;
}

function updateSessionButtons(isActive) {
  const startBtn = $("open-session-dlg");
  const stopBtn = $("stop-session-btn");
  startBtn.className = isActive ? "" : "btn-primary";
  stopBtn.className = isActive ? "btn-danger" : "";
  stopBtn.disabled = !isActive;
}

async function refreshState() {
  try {
    const s = await (await fetch("/api/state")).json();
    proto = s.protocol || "idle";
    const isActive = Boolean(s.active) && proto !== "idle" && !s.finished;
    updateSessionButtons(isActive);
    const isBip = proto === "bacnet-ip";
    $("proto-badge").textContent = proto === "idle" ? "Idle" : (isBip ? "BACnet/IP" : "BACnet MS/TP");
    $("proto-badge").hidden = $("kpis").hidden = proto === "idle";
    $("quiet-wrap").style.display = isBip ? "none" : "flex";
    $("s-noise-box").style.display = isBip ? "none" : "flex";
    $("addr-lbl").textContent = isBip ? "IP" : "MAC";
    $("th-node").textContent = isBip ? "Endpoint" : "MAC";
    $("nodes-title").textContent = isBip ? "Endpoints" : "Nodes";
    $("s-util-lbl").textContent = isBip ? "rate (10 s)" : "bus util (10 s)";
    $("s-crc-lbl").textContent = isBip ? "BVLC errors" : "CRC errors";
    $("s-nodes-lbl").textContent = isBip ? "endpoints" : "nodes";

    $("s-frames").textContent = (s.frames || 0).toLocaleString();
    $("s-fps").textContent = s.frames_per_s || 0;
    $("s-util").textContent = isBip ? ((s.kbps ?? 0) + " kbps") : ((s.utilization_pct ?? 0) + "%");
    $("s-crc").textContent = s.crc_errors || 0;
    $("s-crc-box").classList.toggle("bad", (s.crc_errors || 0) > 0);
    $("s-noise").textContent = (s.noise_bytes || 0).toLocaleString();
    $("s-nodes").textContent = (s.nodes || []).length;

    if (s.error) setStatus("Error: " + s.error, true);
    else if (proto === "idle") setStatus("No active session", false);
    else if (s.finished) setStatus(s.source + " (finished)", false);
    else setStatus(isBip ? s.source : (s.source + " @ " + s.baud + " baud"), false);

    const nb = document.querySelector("#nodes tbody"); nb.replaceChildren();
    for (const n of (s.nodes || [])) {
      const tr = el("tr");
      tr.append(el("td", "", n.mac), el("td", "", n.frames), el("td", "", n.data_frames),
        el("td", "", n.device_instance ?? ""), el("td", "", n.vendor ?? (n.vendor_id ?? "")));
      nb.append(tr);
    }
    const sv = $("services"); sv.replaceChildren();
    const ent = Object.entries(s.services || {});
    if (!ent.length) sv.append(el("div", "empty pad", "No application traffic yet."));
    for (const [k, v] of ent) { const d = el("div", "svc"); d.append(el("span", "", k), el("span", "", v)); sv.append(d); }
    renderDevice(s.device);
  } catch { setStatus("UI cannot reach server", true); }
}

function renderDevice(dev) {
  $("dev-empty").hidden = Boolean(dev);
  $("dev-card").hidden = !dev;
  if (!dev) return;
  if (dev.protocol === "bacnet-ip") {
    $("dev-badge").textContent = dev.mac;
    $("dev-meta").textContent = dev.name + " (Device," + dev.instance + ")";
  } else {
    $("dev-badge").textContent = "MAC " + dev.ts + " (" + dev.state + ")";
    $("dev-meta").textContent = dev.name + " (Device," + dev.instance + ") | NS=" + dev.ns + " | tokens=" + dev.token_count + " | q=" + dev.queue_len;
  }
  const pb = document.querySelector("#points tbody");
  const activeEl = document.activeElement;
  if (!activeEl || !pb.contains(activeEl)) {
    pb.replaceChildren();
    for (const p of dev.points) {
      const tr = el("tr");
      tr.append(el("td", "", p.type_name.replace("analog-", "A").replace("binary-", "B").replace("multi-state-", "MS").replace("input", "I").replace("output", "O").replace("value", "V") + ":" + p.instance), el("td", "", p.name));
      const tdv = el("td"), inp = document.createElement("input");
      inp.type = "text"; inp.value = p.value; inp.style.width = "72px";
      tdv.append(inp);
      const tdb = el("td"), btn = el("button", "", "Set");
      btn.disabled = isSafeMode();
      btn.onclick = async () => {
        if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
        const num = Number(inp.value);
        await postJson("/api/device/point", { obj_type: p.obj_type, instance: p.instance, value: Number.isNaN(num) ? inp.value : num });
        $("dev-msg").textContent = "Updated " + p.name;
        refreshState();
      };
      tdb.append(btn);
      tr.append(tdv, tdb);
      pb.append(tr);
    }
  }
  const dr = $("dev-resps"); dr.replaceChildren();
  for (const r of [...(dev.responses || [])].reverse().slice(0, 12)) {
    const line = el("div", r.ok ? "" : "bad");
    const req = r.request ? (r.request.service + " " + r.src + " -> ") : ("#" + r.invoke_id + " " + r.src + " -> ");
    line.textContent = req + (r.ok ? JSON.stringify(r.value) : (r.pdu + ": " + r.error));
    dr.append(line);
  }
}

$("btn-whois").onclick = async () => {
  if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
  await postJson("/api/device/whois", {});
  $("dev-msg").textContent = "Queued Who-Is";
};
$("btn-read").onclick = async () => {
  const rawDst = $("rw-dst").value.trim();
  const dst = proto === "bacnet-ip" ? rawDst : +rawDst;
  const r = await postJson("/api/device/read", { dst, obj_type: $("rw-type").value, instance: +$("rw-inst").value, prop_id: +$("rw-prop").value });
  $("dev-msg").textContent = r.ok ? ("Read #" + r.invoke_id + " queued") : r.error;
};
$("btn-write").onclick = async () => {
  if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
  const rawDst = $("rw-dst").value.trim();
  const dst = proto === "bacnet-ip" ? rawDst : +rawDst;
  const raw = $("rw-val").value, num = Number(raw);
  const r = await postJson("/api/device/write", {
    dst, obj_type: $("rw-type").value, instance: +$("rw-inst").value,
    prop_id: +$("rw-prop").value, value: (raw !== "" && !Number.isNaN(num)) ? num : raw,
  });
  $("dev-msg").textContent = r.ok ? ("Write #" + r.invoke_id + " queued") : r.error;
};

$("health-btn").onclick = async () => {
  const panel = $("health-panel"), body = $("health-body"), badge = $("health-badge");
  panel.hidden = false; body.textContent = "Analyzing...";
  const r = await (await fetch("/api/analyze")).json();
  if (r.error) { body.textContent = r.error; return; }
  const findingsList = r.findings || [];
  const hasCrit = findingsList.some(f => f.severity === "critical");
  const hasWarn = findingsList.some(f => f.severity === "warn");
  badge.className = "pill " + (hasCrit ? "critical" : (hasWarn ? "warn" : "ok"));
  badge.textContent = hasCrit ? "CRITICAL" : (hasWarn ? "WARNING" : "HEALTHY");
  const findings = findingsList.map(f => "[" + f.severity.toUpperCase() + "] " + (f.message || f.summary));
  const show = head => {
    body.replaceChildren(el("div", "", head));
    const list = el("ul", "recs-list");
    for (const f of findings.length ? findings : ["No issues detected"]) list.append(el("li", "", f));
    body.append(list);
  };
  if (r.protocol === "bacnet-ip") {
    const lat = r.traffic?.app_latency_ms?.p95 != null ? (r.traffic.app_latency_ms.p95 + "ms") : "n/a";
    show("Packets: " + r.summary.packets + " | Endpoints: " + r.summary.endpoints + " | Devices: " + r.summary.devices + " | Broadcast: " + r.summary.broadcast_pct + "% | App p95: " + lat);
  } else {
    const rot = r.token?.rotation_ms?.p50 != null ? ("p50=" + r.token.rotation_ms.p50 + "ms p95=" + r.token.rotation_ms.p95 + "ms") : "n/a";
    show("Frames: " + r.summary.frames + " | Masters: " + (r.summary.masters || []).join(",") + " | Rotation: " + rot + " | Failed passes: " + (r.token?.failed_passes ?? 0));
  }
};
$("health-close").onclick = () => { $("health-panel").hidden = true; };

// --- Session & Point Modals ---
$("open-session-dlg").onclick = () => { loadSerialPorts(); $("session-dlg").showModal(); };
function showSessionFields() {
  for (const l of document.querySelectorAll("#session-form [data-modes]")) l.hidden = !l.dataset.modes.split(" ").includes($("sess-mode").value);
}
$("sess-mode").onchange = showSessionFields;
showSessionFields();
$("sess-cancel").onclick = () => $("session-dlg").close();
$("session-form").onsubmit = async e => {
  e.preventDefault();
  const res = await postJson("/api/session/start", {
    mode: $("sess-mode").value,
    port: $("sess-port").value.trim(),
    baud: +$("sess-baud").value,
    mac: +$("sess-mac").value,
    bind: $("sess-bind").value.trim(),
    udp_port: +$("sess-uport").value,
    bbmd: $("sess-bbmd").value.trim(),
    instance: +$("sess-inst").value,
  });
  if (res.error) { showToast(res.error, "err"); return; }
  $("session-dlg").close();
  clearFrames();
  since = lastSeq = 0;
  await refreshState();
  startFrameStream(); // the old stream would keep waiting for the last session's frame numbers
};
$("stop-session-btn").onclick = async () => { await postJson("/api/session/stop", {}); refreshState(); };

$("open-add-pt").onclick = () => $("point-dlg").showModal();
$("pt-cancel").onclick = () => $("point-dlg").close();
$("point-form").onsubmit = async e => {
  e.preventDefault();
  const raw = $("pt-val").value, num = Number(raw);
  const res = await postJson("/api/device/point", {
    create: true,
    obj_type: $("pt-type").value,
    instance: +$("pt-inst").value,
    name: $("pt-name").value.trim(),
    value: (raw !== "" && !Number.isNaN(num)) ? num : raw,
    writable: $("pt-writable").checked,
  });
  if (res.error) { showToast(res.error, "err"); return; }
  $("point-dlg").close();
  refreshState();
};

// --- Capture Analyzer ---
function showAnalysis(r) {
  if (r.error) { showToast(r.error, "err"); return; }
  lastAnalysis = r;
  $("an-results").hidden = false;
  const flist = r.findings || [];
  const hasCrit = flist.some(f => f.severity === "critical");
  const hasWarn = flist.some(f => f.severity === "warn");
  const pill = $("an-health-pill");
  pill.className = "pill " + (hasCrit ? "critical" : (hasWarn ? "warn" : "ok"));
  pill.textContent = hasCrit ? "CRITICAL" : (hasWarn ? "WARNING" : "HEALTHY");
  const isBip = r.protocol === "bacnet-ip" || Boolean(r.bvlc);
  $("an-title").textContent = (r.label || "Capture") + " (" + (isBip ? "BACnet/IP" : "BACnet MS/TP") + ")";
  const s = r.summary || {};
  const kpis = isBip
    ? [["Packets", s.packets], ["Duration", s.duration_s + "s"], ["Rate", s.packets_per_s + " pkt/s"], ["Broadcasts", s.broadcast_pct + "%"], ["Devices", s.devices], ["App p95", (r.traffic?.app_latency_ms?.p95 ?? "-") + " ms"]]
    : [["Frames", s.frames], ["Duration", s.duration_s + "s"], ["Bus Util", s.utilization_pct + "%"], ["CRC Err", s.crc_error_pct + "%"], ["Masters", (s.masters || []).length], ["Rot p95", (r.token?.rotation_ms?.p95 ?? "-") + " ms"]];
  const kg = $("an-kpis"); kg.replaceChildren();
  for (const [k, v] of kpis) {
    const c = el("div", "kpi-card"); c.append(el("span", "", k), el("b", "", String(v))); kg.append(c);
  }
  const tl = r.timeline || [];
  if (!tl.length) $("an-chart").textContent = "No timeline data.";
  else {
    const maxV = Math.max(isBip ? 1 : 100, ...tl.map(x => Number(x[isBip ? "packets" : "utilization_pct"] || 0)));
    const bars = tl.map((x, i) => {
      const v = Number(x[isBip ? "packets" : "utilization_pct"] || 0);
      const bh = Math.max(2, (v / maxV) * 90);
      const xPos = (i / Math.max(1, tl.length)) * 700;
      const bw = Math.max(2, 700 / Math.max(1, tl.length) - 1);
      return `<rect x="${xPos.toFixed(1)}" y="${(100 - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="var(--live)"/>`;
    }).join("");
    $("an-chart").innerHTML = `<svg viewBox="0 0 700 105" preserveAspectRatio="none" style="width:100%;height:120px;display:block">${bars}</svg>`;
    const every = tl.length > 1 ? tl[1].t_s - tl[0].t_s : s.duration_s, top = Math.max(...tl.map(x => Number(x[isBip ? "packets" : "utilization_pct"] || 0)));
    $("an-chart").append(el("div", "muted", `${isBip ? "Packets" : "Bus use"} in each ${Math.round(every * 10) / 10} s from start to end. Highest: ${top}${isBip ? "" : "%"}`));
  }
  const fd = $("an-findings"); fd.replaceChildren();
  if (!(r.findings || []).length) fd.append(el("span", "pill ok", "No issues detected"));
  else {
    const tbl = el("table");
    tbl.innerHTML = "<thead><tr><th>Severity</th><th>Code</th><th>Detail</th></tr></thead>";
    const tb = el("tbody");
    for (const f of r.findings) {
      const tr = el("tr"), td1 = el("td");
      td1.append(el("span", "pill " + f.severity, f.severity.toUpperCase()));
      tr.append(td1, el("td", "", f.code), el("td", "", f.message || f.summary || ""));
      tb.append(tr);
    }
    tbl.append(tb); fd.append(tbl);
  }
  const gr = $("an-groups"); gr.replaceChildren();
  const gt = el("table");
  gt.innerHTML = "<thead><tr><th>Group</th><th>App p95 (ms)</th></tr></thead>";
  const gtb = el("tbody");
  for (const [gn, g] of Object.entries(r.groups || {})) {
    const tr = el("tr"); tr.append(el("td", "", gn), el("td", "", String(g.app_latency_ms?.p95 ?? "-"))); gtb.append(tr);
  }
  gt.append(gtb); gr.append(gt);

  const dv = $("an-devices"); dv.replaceChildren();
  const dt = el("table");
  dt.innerHTML = "<thead><tr><th>Device</th><th>Address</th><th>Vendor</th></tr></thead>";
  const dtb = el("tbody");
  for (const [k, d] of Object.entries(r.devices || {})) {
    const tr = el("tr");
    tr.append(el("td", "", "Device," + (d.instance ?? k)), el("td", "", isBip ? (d.ip + ":" + d.port) : ("MAC " + k)), el("td", "", d.vendor || d.vendor_id));
    dtb.append(tr);
  }
  dt.append(dtb); dv.append(dt);
}

async function uploadPcapFile(file) {
  if (!file) return;
  const baud = +$("an-baud").value || 38400;
  const buf = await file.arrayBuffer();
  const res = await apiFetch(`/api/analyze/upload?baud=${baud}&label=${encodeURIComponent(file.name)}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: buf,
  });
  showAnalysis(await res.json());
}
$("upload-btn").onclick = () => uploadPcapFile($("pcap-file").files[0]);
const dz = $("dropzone");
dz.addEventListener("dragover", e => { e.preventDefault(); dz.classList.add("drag"); });
dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
dz.addEventListener("drop", e => { e.preventDefault(); dz.classList.remove("drag"); uploadPcapFile(e.dataTransfer.files[0]); });

for (const b of document.querySelectorAll(".scn-btn")) {
  b.onclick = async () => {
    const r = await postJson("/api/analyze/scenario", { scenario: b.dataset.scn, duration_s: 30 });
    showAnalysis(r);
  };
}
$("an-json-btn").onclick = () => {
  if (!lastAnalysis) return;
  const blob = new Blob([JSON.stringify(lastAnalysis, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = (lastAnalysis.label || "analysis") + ".json";
  a.click();
};

// --- BACnet Object Browser (YABE + Siemens Style) ---
let walkedDevice = null, inspectedObj = null, watchlist = [], watchTimer = null;

function browserTarget() {
  const raw = $("exp-ip").value.trim();
  const base = {
    target_ip: raw,
    port: +$("exp-uport").value || 47808,
    bind: selectedBindIp || "0.0.0.0",
    dnet: $("exp-dnet").value.trim() ? +$("exp-dnet").value : null,
    dadr: $("exp-dadr").value.trim(),
  };
  if (isMstpBrowser()) {
    base.transport = "mstp";
    base.dst = raw === "" ? null : +raw;
  } else {
    base.transport = "ip";
  }
  if (selectedDeviceInstance !== null) base.device_instance = selectedDeviceInstance;
  return base;
}

// Controllers send 32-bit reals, so 72.4 arrives as 72.4000015
const tidy = v => typeof v === "number" ? String(Number(v.toPrecision(7))) : String(v);

function renderObjectTree() {
  const box = $("exp-tree");
  box.replaceChildren();
  if (!walkedDevice || !(walkedDevice.objects || []).length) {
    box.append(el("div", "empty", "No objects loaded. Click Load Points on a controller."));
    return;
  }
  const q = $("exp-obj-filter").value.trim().toLowerCase();
  const filtered = walkedDevice.objects.filter(o =>
    !q || `${o.type_name} ${o.instance} ${o.name || ""}`.toLowerCase().includes(q)
  );
  if (!filtered.length) {
    box.append(el("div", "empty", "No matching objects."));
    return;
  }
  for (const o of filtered) {
    const btn = el("button", "tree-item");
    btn.type = "button";
    if (inspectedObj && inspectedObj.obj_type === o.obj_type && inspectedObj.instance === o.instance) {
      btn.classList.add("active");
    }
    const pvTxt = o.display_value ?? (o.present_value !== null && o.present_value !== undefined ? tidy(o.present_value) : "");
    btn.append(
      el("span", "", `${o.name || o.type_name} (${o.type_name},${o.instance})`),
      el("span", "muted", pvTxt)
    );
    btn.onclick = () => inspectSelectedObject(o.obj_type, o.instance);
    box.append(btn);
  }
}

$("exp-obj-filter").addEventListener("input", renderObjectTree);
if ($("safe-mode")) $("safe-mode").addEventListener("change", applySafeMode);
if ($("exp-transport")) {
  $("exp-transport").onchange = () => {
    const mstp = isMstpBrowser();
    selectedDeviceInstance = null;
    $("exp-ip").placeholder = mstp ? "MS/TP MAC address (e.g. 5)" : "Controller IP (or MAC for MS/TP)";
    $("exp-msg").textContent = mstp
      ? "MS/TP mode: start an active MS/TP session, then click Scan Network."
      : "Click Scan to find controllers on the network.";
  };
}

async function walkSelectedDevice() {
  const t = browserTarget();
  if (!t.target_ip) { $("exp-msg").textContent = isMstpBrowser() ? "Enter MS/TP MAC" : "Enter Target IP"; return; }
  saveRecentTarget(t.target_ip);
  const url = isMstpBrowser() ? "/api/mstp/walk" : "/api/ip/walk";
  $("exp-msg").textContent = `Loading points from ${t.target_ip}...`;
  const r = await postJson(url, t);
  if (r.error) { $("exp-msg").textContent = r.error; $("exp-output").textContent = r.error; showToast(r.error, "err"); return; }
  walkedDevice = r.device;
  $("exp-msg").textContent = `${walkedDevice.name || "Device"}: ${walkedDevice.objects.length} objects`;
  if ((walkedDevice.warnings || []).length) {
    $("exp-msg").textContent += ` - INCOMPLETE: ${walkedDevice.warnings.join("; ")}`;
    showToast("Point list is incomplete", "warn");
  }
  renderObjectTree();
}

async function inspectSelectedObject(objType, instance) {
  const t = browserTarget();
  const url = isMstpBrowser() ? "/api/mstp/inspect" : "/api/ip/inspect";
  $("insp-title").textContent = `Inspecting ${objType},${instance}...`;
  const r = await postJson(url, { ...t, obj_type: objType, instance });
  if (r.error) { $("exp-output").textContent = r.error; showToast(r.error, "err"); return; }
  inspectedObj = r.object;
  renderObjectTree();
  const unit = inspectedObj.unit_name ? ` ${inspectedObj.unit_name}` : "";
  $("insp-title").textContent = `${inspectedObj.name || inspectedObj.type_name} (${inspectedObj.type_name},${inspectedObj.instance})`;
  $("insp-big-val").textContent = inspectedObj.display_value || `${inspectedObj.present_value ?? "-"}${unit}`;

  const fl = $("insp-flags"); fl.replaceChildren();
  if (inspectedObj.status_flags) {
    for (const [k, v] of Object.entries(inspectedObj.status_flags)) {
      if (v) fl.append(el("span", k === "out_of_service" || k === "overridden" ? "pill warn" : "pill critical", k.toUpperCase()));
    }
    if (!fl.children.length) fl.append(el("span", "pill ok", "NORMAL"));
  }

  $("insp-oos-btn").disabled = isSafeMode();
  $("insp-watch-btn").disabled = false;
  const writable = ["analog-output", "analog-value", "binary-output", "binary-value", "multi-state-value"].includes(inspectedObj.type_name);
  $("insp-write-btn").disabled = isSafeMode() || (!writable && !inspectedObj.out_of_service);
  $("insp-rel-btn").disabled = isSafeMode() || !writable;

  const pb = $("insp-props"); pb.replaceChildren();
  const tbl = el("table");
  tbl.innerHTML = "<thead><tr><th>ID</th><th>Property</th><th>Value</th></tr></thead>";
  const tb = el("tbody");
  for (const p of inspectedObj.properties || []) {
    const tr = el("tr");
    tr.append(el("td", "", String(p.id)), el("td", "", p.name), el("td", "", JSON.stringify(p.value)));
    tb.append(tr);
  }
  tbl.append(tb); pb.append(tbl);

  const pg = $("insp-prio-grid"); pg.replaceChildren();
  const pa = inspectedObj.priority_array || Array(16).fill(null);
  for (let i = 0; i < 16; i++) {
    const slot = el("div", "prio-slot" + (inspectedObj.active_priority === i + 1 ? " active" : ""));
    slot.append(el("span", "", `P${i + 1}: ${pa[i] === null || pa[i] === undefined ? "-" : pa[i]}`));
    if (pa[i] !== null && pa[i] !== undefined) {
      const rb = el("button", "", "×");
      rb.title = `Relinquish P${i + 1}`;
      rb.disabled = isSafeMode();
      rb.onclick = async () => {
        if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
        const ok = await confirmLifeSafety(i + 1, `Release Priority ${i + 1} (Life Safety) on ${inspectedObj.name || inspectedObj.type_name}?`);
        if (!ok) return;
        const relUrl = isMstpBrowser() ? "/api/mstp/relinquish" : "/api/ip/relinquish";
        await postJson(relUrl, { ...browserTarget(), obj_type: inspectedObj.obj_type, instance: inspectedObj.instance, priority: i + 1 });
        inspectSelectedObject(inspectedObj.obj_type, inspectedObj.instance);
      };
      slot.append(rb);
    }
    pg.append(slot);
  }
  $("exp-output").textContent = JSON.stringify(inspectedObj, null, 2);
}

$("exp-discover-btn").onclick = async () => {
  $("exp-msg").textContent = "Discovering...";
  const box = $("exp-devices"); box.replaceChildren();
  if (isMstpBrowser()) {
    const r = await postJson("/api/mstp/discover", { timeout: 1.5 });
    if (r.error) { $("exp-msg").textContent = r.error; showToast(r.error, "err"); return; }
    $("exp-msg").textContent = r.devices.length + " MS/TP device(s) found";
    for (const d of r.devices) {
      const btn = el("button", "tree-item");
      btn.type = "button";
      btn.append(el("span", "", `Device,${d.instance}`), el("span", "muted", `MAC ${d.mac} (${d.vendor || d.vendor_id})`));
      btn.onclick = () => {
        $("exp-ip").value = String(d.mac);
        selectedDeviceInstance = d.instance;
        walkSelectedDevice();
      };
      box.append(btn);
    }
    return;
  }
  const r = await postJson("/api/ip/discover", {
    bind: selectedBindIp || "0.0.0.0",
    broadcast: $("exp-bcast").value.trim(),
    target_port: +$("exp-port").value,
    bbmd: $("exp-bbmd").value.trim(),
    low: $("exp-low").value.trim() ? +$("exp-low").value : null,
    high: $("exp-high").value.trim() ? +$("exp-high").value : null,
    timeout: 2.0,
  });
  if (r.error) { $("exp-msg").textContent = r.error; showToast(r.error, "err"); return; }
  if (r.fallback_port) showToast("UDP 47808 busy — used ephemeral port for Who-Is", "warn");
  $("exp-msg").textContent = r.devices.length + " device(s) found";
  for (const d of r.devices) {
    const net = d.snet !== null && d.snet !== undefined ? ` [Net ${d.snet}]` : "";
    const btn = el("button", "tree-item");
    btn.type = "button";
    btn.append(el("span", "", `Device,${d.instance}${net}`), el("span", "muted", `${d.ip}:${d.port} (${d.vendor})`));
    btn.onclick = () => {
      $("exp-ip").value = d.ip;
      $("exp-uport").value = d.port;
      $("exp-dnet").value = d.snet ?? "";
      // The server reads plain digits as a decimal MAC, and I-Am addresses arrive as hex
      $("exp-dadr").value = d.sadr?.length === 2 ? parseInt(d.sadr, 16) : (d.sadr ?? "").replace(/(..)(?=.)/g, "$1:");
      selectedDeviceInstance = d.instance;
      walkSelectedDevice();
    };
    box.append(btn);
  }
};

$("exp-routers-btn").onclick = async () => {
  $("exp-msg").textContent = "Discovering routers...";
  const r = await postJson("/api/ip/routers", { bind: selectedBindIp || "0.0.0.0", broadcast: $("exp-bcast").value.trim(), target_port: +$("exp-port").value });
  $("exp-msg").textContent = r.error ? r.error : `${r.routers.length} router(s) found`;
  $("exp-output").textContent = JSON.stringify(r, null, 2);
};

$("exp-bdt-btn").onclick = async () => {
  const ip = $("exp-ip").value.trim() || $("exp-bbmd").value.split(":")[0];
  $("exp-output").textContent = JSON.stringify(await postJson("/api/ip/bdt", { bbmd_ip: ip, port: +$("exp-uport").value }), null, 2);
};
$("exp-fdt-btn").onclick = async () => {
  const ip = $("exp-ip").value.trim() || $("exp-bbmd").value.split(":")[0];
  $("exp-output").textContent = JSON.stringify(await postJson("/api/ip/fdt", { bbmd_ip: ip, port: +$("exp-uport").value }), null, 2);
};
$("exp-walk-btn").onclick = () => { selectedDeviceInstance = null; walkSelectedDevice(); };

if ($("exp-snap-btn")) {
  $("exp-snap-btn").onclick = async () => {
    if (isMstpBrowser()) { showToast("Snapshot is currently supported for BACnet/IP targets", "warn"); return; }
    const t = browserTarget();
    if (!t.target_ip) { showToast("Enter a controller IP first", "warn"); return; }
    $("exp-msg").textContent = `Capturing snapshot from ${t.target_ip}...`;
    const r = await postJson("/api/ip/snapshot", t);
    if (r.error) { showToast(r.error, "err"); $("exp-msg").textContent = r.error; return; }
    baselineSnapshot = r.snapshot;
    const count = (baselineSnapshot.points || []).length;
    $("exp-msg").textContent = `Saved baseline snapshot (${count} points)`;
    showToast(`Snapshot saved (${count} points)`, "ok");
  };
}

if ($("exp-diff-btn")) {
  $("exp-diff-btn").onclick = async () => {
    if (isMstpBrowser()) { showToast("Snapshot diff is currently supported for BACnet/IP targets", "warn"); return; }
    if (!baselineSnapshot) { showToast("Click Save Snapshot first to capture a baseline", "warn"); return; }
    const t = browserTarget();
    if (!t.target_ip) { showToast("Enter a controller IP first", "warn"); return; }
    $("exp-msg").textContent = `Comparing live controller ${t.target_ip} against snapshot...`;
    const cur = await postJson("/api/ip/snapshot", t);
    if (cur.error) { showToast(cur.error, "err"); $("exp-msg").textContent = cur.error; return; }
    const d = await postJson("/api/snapshot/diff", { before: baselineSnapshot, after: cur.snapshot });
    if (d.error) { showToast(d.error, "err"); return; }
    const changes = d.changes || [];
    $("exp-msg").textContent = changes.length ? `${changes.length} change(s) detected` : "No changes since snapshot";
    showToast(changes.length ? `${changes.length} change(s) found` : "No changes since snapshot", changes.length ? "warn" : "ok");
    if ((d.warnings || []).length) {
      $("exp-msg").textContent += ` - ${d.warnings.join("; ")}`;
      showToast("Comparison used an incomplete snapshot", "warn");
    }
    $("exp-output").textContent = JSON.stringify(d, null, 2);
  };
}

$("insp-write-btn").onclick = async () => {
  if (!inspectedObj) return;
  if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
  const prio = +$("insp-prio").value;
  const raw = $("insp-wval").value.trim(), num = Number(raw), minutes = $("insp-hold").value;
  if (minutes && !inspectedObj.priority_array) { showToast("This point has no priority array, so it cannot be released later", "warn"); return; }
  const ok = await confirmLifeSafety(prio, `Override ${inspectedObj.name || inspectedObj.type_name} to "${raw}" at Priority ${prio} (Life Safety)?`);
  if (!ok) return;
  const url = isMstpBrowser() ? "/api/mstp/write" : "/api/ip/write";
  const r = await postJson(url, {
    ...browserTarget(),
    obj_type: inspectedObj.obj_type,
    instance: inspectedObj.instance,
    value: (raw !== "" && !Number.isNaN(num)) ? num : raw,
    priority: prio,
    minutes,
  });
  if (r.error || r.ok === false) showToast(r.error || `${r.pdu}: failed`, "err");
  else showToast(`Wrote priority ${prio}${minutes ? `, released in ${overrideTime(minutes * 60)}` : ""}`, "ok");
  refreshLedger();
  $("exp-output").textContent = JSON.stringify(r, null, 2);
  inspectSelectedObject(inspectedObj.obj_type, inspectedObj.instance);
};

$("insp-rel-btn").onclick = async () => {
  if (!inspectedObj) return;
  if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
  const prio = +$("insp-prio").value;
  const ok = await confirmLifeSafety(prio, `Release Priority ${prio} (Life Safety) on ${inspectedObj.name || inspectedObj.type_name}?`);
  if (!ok) return;
  const url = isMstpBrowser() ? "/api/mstp/relinquish" : "/api/ip/relinquish";
  const r = await postJson(url, {
    ...browserTarget(),
    obj_type: inspectedObj.obj_type,
    instance: inspectedObj.instance,
    priority: prio,
  });
  if (r.error || r.ok === false) showToast(r.error || `${r.pdu}: failed`, "err");
  else showToast(`Released priority ${prio}`, "ok");
  $("exp-output").textContent = JSON.stringify(r, null, 2);
  inspectSelectedObject(inspectedObj.obj_type, inspectedObj.instance);
};

$("insp-oos-btn").onclick = async () => {
  if (!inspectedObj) return;
  if (isSafeMode()) { showToast("Blocked by Read-Only Safe Mode", "warn"); return; }
  const nextOos = !Boolean(inspectedObj.out_of_service);
  const url = isMstpBrowser() ? "/api/mstp/write" : "/api/ip/write";
  const r = await postJson(url, {
    ...browserTarget(),
    obj_type: inspectedObj.obj_type,
    instance: inspectedObj.instance,
    prop_id: 81,
    value: nextOos,
    value_type: "bool",
  });
  if (r.error || r.ok === false) showToast(r.error || `${r.pdu}: failed`, "err");
  $("exp-output").textContent = JSON.stringify(r, null, 2);
  inspectSelectedObject(inspectedObj.obj_type, inspectedObj.instance);
};

$("insp-watch-btn").onclick = () => {
  if (!inspectedObj) return;
  const t = browserTarget();
  const key = `${t.transport}:${inspectedObj.ip || t.dst}:${inspectedObj.port || 0}:${inspectedObj.obj_type}:${inspectedObj.instance}`;
  if (!watchlist.some(w => w.key === key)) {
    watchlist.push({
      key,
      transport: t.transport,
      bind: t.bind,
      target: t,
      obj_type: inspectedObj.obj_type,
      type_name: inspectedObj.type_name,
      instance: inspectedObj.instance,
      name: inspectedObj.name || `${inspectedObj.type_name},${inspectedObj.instance}`,
      unit: inspectedObj.unit_name || "",
      history: inspectedObj.present_value !== null && inspectedObj.present_value !== undefined ? [Number(inspectedObj.present_value)] : [],
      value: inspectedObj.present_value,
    });
    saveWatchlist();
  }
  renderWatchlist();
};

function sparkSvg(vals) {
  const nums = vals.filter(v => !Number.isNaN(v));
  if (nums.length < 2) return "";
  const min = Math.min(...nums), max = Math.max(...nums), span = max - min || 1;
  const pts = nums.map((v, i) => `${(i / (nums.length - 1)) * 90},${22 - ((v - min) / span) * 18}`).join(" ");
  return `<svg width="90" height="24" viewBox="0 0 90 24"><polyline fill="none" stroke="var(--live)" stroke-width="1.8" points="${pts}"/></svg>`;
}

function renderWatchlist() {
  const box = $("watchlist-box"); box.replaceChildren();
  if (!watchlist.length) {
    box.append(el("div", "empty", 'Click "+ Watch" on any point to monitor it live with trend sparklines.'));
    return;
  }
  const tbl = el("table");
  tbl.innerHTML = "<thead><tr><th>Object</th><th>Name</th><th>Value</th><th>Trend</th><th></th></tr></thead>";
  const tb = el("tbody");
  for (const w of watchlist) {
    const tr = el("tr");
    const tdTrend = el("td"); tdTrend.innerHTML = sparkSvg(w.history);
    const tdRm = el("td"), rm = el("button", "", "Remove");
    rm.onclick = () => { watchlist = watchlist.filter(x => x.key !== w.key); saveWatchlist(); renderWatchlist(); };
    tdRm.append(rm);
    tr.append(el("td", "", `${w.type_name},${w.instance}`), el("td", "", w.name), el("td", "", `${tidy(w.value ?? "-")} ${w.unit}`), tdTrend, tdRm);
    tb.append(tr);
  }
  tbl.append(tb); box.append(tbl);
}

async function pollWatchlist() {
  for (const w of watchlist) {
    let r;
    if (w.transport === "mstp") {
      r = await postJson("/api/mstp/inspect", { ...w.target, obj_type: w.obj_type, instance: w.instance });
      if (r.ok && r.object) r = { ok: true, value: r.object.present_value };
    } else {
      r = await postJson("/api/ip/read", { ...w.target, bind: w.bind || selectedBindIp || "0.0.0.0", obj_type: w.obj_type, instance: w.instance, prop_id: 85 });
    }
    if (r.ok) {
      w.value = r.value;
      const n = Number(r.value);
      if (!Number.isNaN(n)) {
        w.history.push(n);
        if (w.history.length > 30) w.history.shift();
      }
    }
  }
  saveWatchlist();
  renderWatchlist();
}

$("watch-poll-btn").onclick = pollWatchlist;
$("watch-interval").onchange = () => {
  if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
  const ms = +$("watch-interval").value;
  if (ms > 0) watchTimer = setInterval(pollWatchlist, ms);
};

function downloadCsv(filename, rowsArr) {
  const txt = rowsArr.map(r => r.map(v => `"${String(v ?? "").replaceAll('"', '""')}"`).join(",")).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([txt], { type: "text/csv" }));
  a.download = filename;
  a.click();
}

$("exp-csv-btn").onclick = () => {
  if (!walkedDevice) return;
  const rowsArr = [["device_instance", "obj_type", "type_name", "instance", "name", "present_value"]];
  for (const o of walkedDevice.objects || []) rowsArr.push([walkedDevice.instance, o.obj_type, o.type_name, o.instance, o.name, o.present_value]);
  downloadCsv(`device_${walkedDevice.instance}_objects.csv`, rowsArr);
};
$("watch-csv-btn").onclick = () => {
  const rowsArr = [["object", "name", "value", "unit"]];
  for (const w of watchlist) rowsArr.push([`${w.type_name},${w.instance}`, w.name, w.value, w.unit]);
  downloadCsv("watchlist.csv", rowsArr);
};

// --- System, Serial Ports & Auto-Baud ---
async function loadSerialPorts() {
  try {
    const data = await (await fetch("/api/ports")).json();
    const ports = data.ports || [];
    for (const selId of ["sess-port", "tool-port"]) {
      const sel = $(selId);
      if (!sel) continue;
      sel.replaceChildren();
      if (!ports.length) {
        const opt = document.createElement("option");
        opt.value = ""; opt.textContent = "(no COM ports detected)";
        sel.append(opt);
      } else {
        for (const p of ports) {
          const opt = document.createElement("option");
          opt.value = p.device;
          opt.textContent = p.description ? `${p.device} — ${p.description}` : p.device;
          sel.append(opt);
        }
      }
    }
  } catch {}
}

$("ports-refresh").onclick = loadSerialPorts;
$("tool-autobaud").onclick = async () => {
  const port = $("tool-port").value;
  if (!port) { $("tool-autobaud-out").textContent = "Select a COM port first."; return; }
  $("tool-autobaud-out").textContent = `Scanning ${port} across 9600–115200 baud...`;
  const r = await postJson("/api/mstp/autobaud", { port, sample_s: 1.0 });
  $("tool-autobaud-out").textContent = JSON.stringify(r, null, 2);
};

async function loadDoctor() {
  const d = await (await fetch("/api/doctor")).json();
  const cards = [
    ["Admin Rights", d.platform.is_admin ? "Administrator" : "Standard User (OK)"],
    ["Serial Backend", d.serial.backend],
    ["COM / Serial Ports", String(d.serial.ports.length)],
    ["UDP 47808", d.network.udp_47808_bindable ? "Bindable" : "Busy / Restricted"],
    ["Loopback UI", d.network.http_loopback_ok ? "127.0.0.1 OK" : "Blocked"],
    ["Local IPv4", d.network.ipv4_addresses.join(", ") || "None"],
  ];
  const cg = $("doc-cards"); cg.replaceChildren();
  for (const [k, v] of cards) {
    const c = el("div", "kpi-card"); c.append(el("span", "", k), el("b", "", v)); cg.append(c);
  }
  const dr = $("doc-recs"); dr.replaceChildren();
  for (const r of d.recommendations) dr.append(el("li", "", r));
}
$("doc-refresh").onclick = loadDoctor;

async function loadLocalNetwork() {
  try {
    const data = await (await fetch("/api/network")).json();
    const box = $("exp-local-ips");
    if (!box) return;
    box.replaceChildren();
    const ifaces = data.interfaces || [];
    if (!ifaces.length) {
      box.append(el("span", "pill warn", "No active IPv4 network — check Ethernet cable / adapter"));
      return;
    }
    for (const nic of ifaces) {
      const gw = nic.gateway ? ` (gw ${nic.gateway})` : "";
      const warnTxt = nic.apipa ? " [APIPA - check static IP!]" : "";
      const isActive = selectedBindIp === nic.ip;
      const btn = el("button", "nic-pill" + (nic.apipa ? " warn" : "") + (isActive ? " active" : ""), `${nic.adapter}: ${nic.cidr}${gw}${warnTxt}`);
      btn.type = "button";
      btn.title = `Click to bind to ${nic.ip} and set Broadcast IP to ${nic.broadcast}`;
      btn.onclick = () => {
        selectedBindIp = nic.ip;
        $("exp-bcast").value = nic.broadcast;
        for (const p of box.querySelectorAll(".nic-pill")) p.classList.remove("active");
        btn.classList.add("active");
        $("exp-msg").textContent = `Bound to ${nic.ip} | Broadcast ${nic.broadcast} (${nic.adapter})`;
      };
      box.append(btn);
    }
  } catch {}
}
if ($("exp-net-refresh")) $("exp-net-refresh").onclick = loadLocalNetwork;

// --- Server-Side Safe Mode, Override Ledger, Profiles, Topology, SSE, Compare & Siemens ---
async function syncSafeModeFromServer() {
  try {
    const r = await (await fetch("/api/safe-mode")).json();
    const cb = $("safe-mode");
    if (!cb) return;
    cb.checked = Boolean(r.read_only);
    cb.disabled = Boolean(r.locked);
    if (r.locked) cb.title = "Locked ON by server --read-only flag";
    applySafeMode();
  } catch {}
}

if ($("safe-mode")) {
  $("safe-mode").addEventListener("change", async () => {
    try {
      const r = await postJson("/api/safe-mode", { read_only: $("safe-mode").checked });
      if (r.error) showToast(r.error, "err");
      await syncSafeModeFromServer();
    } catch {}
  });
}

let activeOverrides = [], ledgerTimer = 0;
const overrideTime = s => s > 5400 ? `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min` : s > 90 ? `${Math.ceil(s / 60)} min` : `${s} s`;
function describeOverride(e) {
  const where = e.transport === "mstp" ? `MAC ${e.target}` : e.target + (e.dnet !== null ? ` net ${e.dnet}:${e.dadr}` : "");
  const what = e.priority === null ? "out of service" : `= ${e.new_value} @ P${e.priority}`;
  return `${where}  ${e.type_name},${e.instance}  ${what}` +
    (e.left === null ? "" : e.release_error ? `  [not released yet: ${e.release_error}]` : `  [${overrideTime(e.left)} left]`) +
    (e.confirmed ? "" : "  [unconfirmed]") + (e.this_session ? "" : `  [earlier session, ${e.ts_iso}]`);
}
function listOverrides(entries) {
  return entries.slice(0, 15).map(describeOverride).join("\n") +
    (entries.length > 15 ? `\n...and ${entries.length - 15} more` : "");
}

async function refreshLedger() {
  clearTimeout(ledgerTimer);
  try {
    const r = await (await fetch("/api/ledger")).json();
    const badge = $("override-badge");
    const relBtn = $("ledger-release-all-btn");
    const count = r.active_count || 0;
    const hadTimed = activeOverrides.some(e => e.left !== null), had = activeOverrides.length;
    activeOverrides = r.active || [];
    const timed = activeOverrides.filter(e => e.left !== null);
    if (timed.length) { clearTimeout(ledgerTimer); ledgerTimer = setTimeout(refreshLedger, 3000); }
    if (hadTimed && count < had && inspectedObj) inspectSelectedObject(inspectedObj.obj_type, inspectedObj.instance); // show that it was released
    if (badge) {
      badge.textContent = `Active Overrides: ${count}` + (timed.some(e => e.release_error) ? ", a release failed, still trying"
        : timed.length ? `, next release in ${overrideTime(Math.min(...timed.map(e => e.left)))}` : "");
      badge.className = count > 0 || r.error ? "pill warn" : "pill ok";
      badge.title = r.error || listOverrides(activeOverrides);
    }
    if (relBtn) relBtn.disabled = count === 0 || isSafeMode();
  } catch {}
}
if ($("ledger-refresh-btn")) $("ledger-refresh-btn").onclick = refreshLedger;
if ($("ledger-release-all-btn")) {
  $("ledger-release-all-btn").onclick = async () => {
    await refreshLedger();
    const chosen = activeOverrides;
    if (!chosen.length) return;
    const old = chosen.some(e => !e.this_session)
      ? "\n\nSome are from earlier sessions. Make sure this computer is at the same site." : "";
    if (!confirm(`Release ${chosen.length} override(s)?\n\n${listOverrides(chosen)}${old}`)) return;
    const r = await postJson("/api/ledger/release-all", { ids: chosen.map(e => e.id) });
    if (r.error) { showToast(r.error, "err"); return; }
    showToast(`Released ${(r.released || []).length} override(s)${(r.failed || []).length ? `, ${(r.failed || []).length} failed` : ""}`);
    await refreshLedger();
    const why = new Map((r.failed || []).map(f => [f.id, f.error]));
    const stuck = activeOverrides.filter(e => why.has(e.id));
    if (stuck.length && confirm(
      `${stuck.length} could not be released:\n\n` +
      stuck.slice(0, 15).map(e => `${describeOverride(e)}\n    ${why.get(e.id)}`).join("\n") +
      "\n\nStop tracking them? They may still be overridden on the controller."
    )) {
      await postJson("/api/ledger/dismiss", { ids: stuck.map(e => e.id) });
      refreshLedger();
    }
  };
}

async function refreshProfiles() {
  try {
    const r = await (await fetch("/api/profiles")).json();
    const sel = $("prof-select");
    if (!sel) return;
    sel.replaceChildren();
    sel.append(el("option", "", "(profiles)"));
    sel.lastChild.value = "";
    for (const p of r.profiles || []) {
      const opt = el("option", "", p.name);
      opt.value = p.name;
      opt._data = p.data;
      sel.append(opt);
    }
  } catch {}
}
if ($("prof-save-btn")) {
  $("prof-save-btn").onclick = async () => {
    const name = prompt("Site profile name:");
    if (!name) return;
    const data = {
      target_ip: $("exp-ip").value.trim(),
      broadcast: $("exp-bcast").value.trim(),
      port: Number($("exp-uport").value) || 47808,
      bbmd: $("exp-bbmd").value.trim(),
      dnet: $("exp-dnet").value.trim(),
      dadr: $("exp-dadr").value.trim(),
    };
    const r = await postJson("/api/profiles", { name, data });
    if (r.error) showToast(r.error, "err");
    else { showToast(`Saved profile '${name}'`); refreshProfiles(); }
  };
}
if ($("prof-load-btn")) {
  $("prof-load-btn").onclick = () => {
    const sel = $("prof-select");
    const opt = sel && sel.selectedOptions && sel.selectedOptions[0];
    if (!opt || !opt._data) return;
    const d = opt._data;
    if (d.target_ip !== undefined) $("exp-ip").value = d.target_ip;
    if (d.broadcast) $("exp-bcast").value = d.broadcast;
    if (d.port) $("exp-uport").value = d.port;
    if (d.bbmd !== undefined) $("exp-bbmd").value = d.bbmd;
    if (d.dnet !== undefined) $("exp-dnet").value = d.dnet;
    if (d.dadr !== undefined) $("exp-dadr").value = d.dadr;
    showToast(`Loaded profile '${opt.value}'`);
  };
}
if ($("prof-del-btn")) {
  $("prof-del-btn").onclick = async () => {
    const name = $("prof-select") && $("prof-select").value;
    if (!name) return;
    await apiFetch("/api/profiles?name=" + encodeURIComponent(name), { method: "DELETE" });
    showToast(`Deleted profile '${name}'`);
    refreshProfiles();
  };
}

if ($("exp-topo-btn")) {
  $("exp-topo-btn").onclick = async () => {
    const panel = $("topo-panel");
    panel.hidden = false;
    $("topo-svg-box").textContent = "Building topology map...";
    try {
      const r = await postJson("/api/ip/topology", {
        broadcast: $("exp-bcast").value.trim() || "255.255.255.255",
        port: Number($("exp-uport").value) || 47808,
        timeout: 1.5,
      });
      if (r.error) { $("topo-svg-box").textContent = r.error; return; }
      if ((r.topology?.devices || []).length || (r.topology?.routers || []).length) $("topo-svg-box").innerHTML = r.svg || "";
      else $("topo-svg-box").textContent = "No devices answered. Check the broadcast address and port, then try again.";
      const fbox = $("topo-findings");
      fbox.replaceChildren();
      for (const f of (r.topology && r.topology.findings) || []) {
        fbox.append(el("div", "pill warn", `[${f.severity}] ${f.message}`));
      }
    } catch (e) {
      $("topo-svg-box").textContent = String(e);
    }
  };
}
if ($("topo-close-btn")) $("topo-close-btn").onclick = () => { $("topo-panel").hidden = true; };

function renderCompareResult(data) {
  const box = $("cmp-output");
  box.replaceChildren();
  if (data.error) { box.append(el("div", "empty", data.error)); return; }
  const cmp = data.comparison || {};
  const text = v => v === null || v === undefined ? "-" : String(v);
  const tbl = el("table");
  const thead = el("thead");
  const hr = el("tr");
  for (const h of ["Metric", cmp.a || "Before", cmp.b || "After", "Delta"]) hr.append(el("th", "", h));
  thead.append(hr);
  const tb = el("tbody");
  for (const row of cmp.overall || []) {
    const tr = el("tr");
    // MS/TP rows are [name, unit, before, after, delta]; BACnet/IP rows have no unit
    const [name, unit, before, after, change] = row.length === 5 ? row : [row[0], "", ...row.slice(1)];
    tr.append(el("td", "", unit ? `${name} (${unit})` : name), el("td", "", text(before)), el("td", "", text(after)), el("td", "", text(change)));
    tb.append(tr);
  }
  tbl.append(thead, tb);
  box.append(tbl);
}

if ($("cmp-run-btn")) {
  $("cmp-run-btn").onclick = async () => {
    const r = await postJson("/api/analyze/compare", {
      scenario_a: $("cmp-scn-a").value,
      scenario_b: $("cmp-scn-b").value,
      baud: Number($("an-baud").value) || 38400,
    });
    renderCompareResult(r);
  };
}
if ($("cmp-files-btn")) {
  $("cmp-files-btn").onclick = async () => {
    const fa = $("cmp-file-a").files[0], fb = $("cmp-file-b").files[0];
    if (!fa || !fb) { showToast("Select both Before and After capture files", "err"); return; }
    const toB64 = f => new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result).split(",")[1] || "");
      fr.onerror = rej;
      fr.readAsDataURL(f);
    });
    const r = await postJson("/api/analyze/compare", {
      a_b64: await toB64(fa),
      b_b64: await toB64(fb),
      label_a: fa.name,
      label_b: fb.name,
      baud: Number($("an-baud").value) || 38400,
    });
    renderCompareResult(r);
  };
}

if ($("si-p2-scan-btn")) {
  $("si-p2-scan-btn").onclick = async () => {
    const raw = $("si-p2-targets").value.trim();
    if (!raw) return;
    $("si-p2-out").textContent = "Scanning...";
    const r = await postJson("/api/siemens/p2/scan", { targets: raw.split(/[\s,]+/).filter(Boolean) });
    $("si-p2-out").textContent = JSON.stringify(r, null, 2);
  };
}
if ($("si-p1-btn")) {
  $("si-p1-btn").onclick = async () => {
    const jsonl = $("si-p1-jsonl").value.trim();
    if (!jsonl) return;
    const r = await postJson("/api/siemens/p1/analyze", { jsonl });
    $("si-p1-out").textContent = JSON.stringify(r, null, 2);
  };
}

// Upgrade live traffic feed to Server-Sent Events with graceful polling fallback
let stream = null, pollTimer = null;
function startFrameStream() {
  stream?.close();
  if (typeof EventSource === "undefined") { pollTimer ??= setInterval(poll, 400); return; }
  const es = stream = new EventSource("/api/frames/stream?since=" + since);
  let opened = false;
  es.onopen = () => { opened = true; };
  es.onmessage = ev => {
    if (paused || es !== stream) return;
    const r = JSON.parse(ev.data);
    if (held) { held.push(...r.frames); return; }
    since = r.last;
    renderFrames(r.frames);
  };
  es.onerror = () => { // the server ends each stream after a while: carry on from the last frame
    es.close();
    if (es !== stream) return;
    if (opened) setTimeout(() => { if (es === stream) startFrameStream(); }, 500);
    else pollTimer ??= setInterval(poll, 400);
  };
}

loadRecentTargets();
loadWatchlist();
renderWatchlist();
applySafeMode();
syncSafeModeFromServer();
refreshLedger();
refreshProfiles();
setInterval(refreshState, 1000);
setInterval(refreshLedger, 3000);
// The protocol decides which frames are quiet, so load it before the first rows
refreshState().then(startFrameStream);
loadLocalNetwork();
