"use strict";
// Point checkout page. All rules live on the server (pointlist.py, job_api.py).
// closeout.js adds issues, snapshots, trends and the report. startup.js adds startup checklists and found controllers.
// balance.js adds air balancing, group.js adds group control, vav.js adds VAV tests, and team.js adds sharing.

const $ = id => document.getElementById(id);
const STATUS = { untested: "To do", pass: "Pass", fail: "Fail", na: "N/A", retest: "Retest", stopped: "Stopped", error: "Not finished" };
const STATUS_PILL = { untested: "info", pass: "ok", fail: "critical", na: "info", retest: "warn", stopped: "warn", error: "critical" };

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  const { cls, ...rest } = props;
  if (cls) node.className = cls;
  Object.assign(node, rest);
  node.append(...children.filter(c => c !== null && c !== undefined && c !== false));
  return node;
}
const button = (label, onclick, cls = "") => el("button", { type: "button", cls, onclick }, label);
const pill = status => el("span", { cls: `pill ${STATUS_PILL[status]}` }, STATUS[status]);

let toastTimer = 0;
function toast(msg, kind = "") {
  $("toast").textContent = msg.charAt(0).toUpperCase() + msg.slice(1);
  $("toast").className = `toast ${kind}`;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, kind === "err" ? 8000 : 3500);
}

// --- Server calls ---
let apiToken = null;
async function post(url, body) {
  const send = async () => {
    if (!apiToken) apiToken = (await (await fetch("/api/token")).json()).token;
    return fetch(url, {
      method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-BACnet-Token": apiToken },
    });
  };
  let res = await send();
  let data = await res.json();
  if (res.status === 403 && (data.error || "").includes("X-BACnet-Token")) { // server was restarted
    apiToken = null;
    res = await send();
    data = await res.json();
  }
  if (data.error) throw new Error(data.error);
  return data;
}
async function getJson(url) {
  const data = await (await fetch(url)).json();
  if (data.error) throw new Error(data.error);
  return data;
}
const jobPost = (path, body) => post(`/api/job/${path}`, { job: job.job, ...body });

// Run a button's action once at a time and show its error
async function busy(btn, action) {
  if (btn.disabled) return;
  btn.disabled = true;
  try { await action(); } catch (e) { toast(e.message, "err"); } finally { btn.disabled = false; }
}

// --- Job ---
let job = null;
let ctrl = null;

async function showJobs() {
  closePoint();
  job = null;
  $("tabs").hidden = $("change-job").hidden = $("sync-now").hidden = true;
  $("job-title").textContent = "Point Checkout";
  $("job-sub").textContent = "Choose or start a job";
  showTab("jobs");
  const { jobs } = await getJson("/api/jobs");
  $("job-list").replaceChildren(...jobs.map(j => el("button", {
    type: "button", cls: "tree-item", title: j.path, disabled: Boolean(j.error), onclick: () => openJob(j.job).catch(e => toast(e.message, "err")),
  }, el("b", {}, j.name), el("span", { cls: "muted" }, j.error || ""))));
  if (!jobs.length) $("job-list").append(el("p", { cls: "muted" }, "No jobs yet."));
}

async function openJob(slug) {
  await reload(slug);
  history.replaceState(null, "", `/job?job=${encodeURIComponent(slug)}`);
  $("tabs").hidden = $("change-job").hidden = false;
  for (const [id, path] of [["dl-results", "results"], ["dl-history", "history"], ["dl-points", "points"], ["dl-tests", "tests"], ["dl-runs", "runs"], ["dl-issues", "issues"]]) {
    $(id).href = `/api/job/${path}.csv?job=${encodeURIComponent(slug)}`;
  }
  ctrl = null;
  testId = draft = null;
  picked.clear();
  resetCloseout();
  resetStartup();
  resetBalance();
  resetGroup();
  resetVav();
  closePoint();
  showTab(job.points.length ? "checkout" : "list");
  if (!job.points.length) $("import-box").open = true;
  render();
  watchRestart(true); // one may still be going from before the page was opened
}

async function reload(slug = job.job) {
  job = await getJson(`/api/job?job=${encodeURIComponent(slug)}`);
}
async function refresh() { await reload(); render(); refreshOverrides(); }

function showTab(name) {
  for (const t of ["jobs", "startup", "checkout", "tests", "vav", "balance", "group", "issues", "snapshots", "trends", "report", "team", "list", "controllers"]) $("tab-" + t).hidden = t !== name;
  for (const b of $("tabs").children) {
    if (b.dataset.tab === name) { b.setAttribute("aria-current", "page"); b.scrollIntoView({ block: "nearest", inline: "center" }); } else b.removeAttribute("aria-current");
  }
}
for (const b of $("tabs").children) b.onclick = () => showTab(b.dataset.tab);
$("change-job").onclick = () => { history.replaceState(null, "", "/job"); showJobs(); };
$("new-job").onsubmit = ev => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    const r = await post("/api/jobs/create", { name: $("new-job-name").value });
    $("new-job-name").value = "";
    await openJob(r.job);
  });
};
$("initials").value = localStorage.getItem("job-initials") || "";
$("initials").onchange = () => localStorage.setItem("job-initials", $("initials").value.trim());

const doneCount = c => c.pass + c.na;
function render() {
  const t = job.progress.total;
  $("job-title").textContent = job.name;
  $("job-sub").textContent = `${doneCount(t)} of ${t.total} done` + (t.fail ? `, ${t.fail} failed` : "") + (t.retest ? `, ${t.retest} to retest` : "");
  $("job-sub").title = job.path;
  renderTeam();
  if (ctrl === null || !job.controllers.some(c => c.name === ctrl)) ctrl = job.controllers[0]?.name ?? null;
  $("ctrl-list").replaceChildren(...job.controllers.map(c => {
    const p = job.progress.controllers[c.name];
    return el("button", {
      type: "button", cls: `ctrl-item${c.name === ctrl ? " active" : ""}`,
      onclick: () => { ctrl = c.name; closePoint(); render(); },
    },
    el("span", { cls: "row-between" }, el("b", {}, c.name), el("span", {}, `${doneCount(p)}/${p.total}`)),
    el("progress", { max: p.total, value: doneCount(p), ariaLabel: `${c.name} progress` }),
    el("span", { cls: "muted" }, [c.binding ? "" : "not found yet", p.fail ? `${p.fail} failed` : "", p.retest ? `${p.retest} retest` : ""].filter(Boolean).join(", ")));
  }));
  renderPoints();
  renderTests();
  renderCloseout();
  renderStartup();
  renderBalance();
  renderGroup();
  renderVav();
  renderList();
  renderControllers();
}

function visiblePoints() {
  const f = $("status-filter").value;
  return job.points.filter(p => p.controller === ctrl && (!f || (f === "todo" ? ["untested", "retest"].includes(p.status) : p.status === f)));
}
function renderPoints() {
  $("points-head").textContent = ctrl ? `${ctrl} points` : "Points";
  $("point-list").replaceChildren(...visiblePoints().map(p => el("button", {
    type: "button", cls: `point-item${cur?.point.id === p.id ? " active" : ""}`, onclick: () => openPoint(p),
  }, el("span", {}, el("b", {}, p.name), el("span", { cls: "muted" }, ` ${p.address || "no address"}`)), pill(p.status))));
  if (!$("point-list").children.length) $("point-list").append(el("p", { cls: "pad muted" }, ctrl ? "Nothing to show." : "Import a points list first."));
}
$("status-filter").onchange = renderPoints;

// --- Checking a point ---
// `cur` is replaced whenever another point opens, so late replies for the old one are ignored.
let cur = null;
let pollTimer = 0;

function closePoint() {
  clearTimeout(pollTimer);
  cur = null;
  $("point-card").replaceChildren(el("p", { cls: "muted" }, "Choose a point to check."));
}

function rangeText(p) {
  if (p.min === null && p.max === null) return "";
  return `${p.min ?? "any"} to ${p.max ?? "any"}`;
}

function openPoint(p) {
  clearTimeout(pollTimer);
  const me = cur = { point: p, object: null, commanded: null, working: false };
  const canCommand = job.command_types.includes(p.obj_type);
  const ui = me.ui = {
    value: el("div", { cls: "hero-val" }, "..."),
    state: el("div", { cls: "muted" }),
    check: el("div", { role: "status" }),
    measured: el("input", { type: "number", step: "any", inputMode: "decimal" }),
    commands: el("div", { cls: "stack-gap" }),
    hold: holdPicker("point", ""),
    release: button("Release", () => release(me), "big"),
    note: el("textarea", { rows: 2, maxLength: 1000 }),
  };
  ui.measured.oninput = () => { clearTimeout(pollTimer); pollTimer = setTimeout(() => readPoint(me), 400); };
  const outcome = (label, o, cls) => el("button", { type: "button", cls: `big ${cls}`, onclick: ev => busy(ev.target, () => saveResult(me, o)) }, label);
  const last = p.last;
  $("point-card").replaceChildren(...[
    el("div", { cls: "row-between" }, el("h2", { cls: "point-name" }, p.name), pill(p.status)),
    el("div", { cls: "muted" }, [p.controller, p.address, p.description, rangeText(p) && `range ${rangeText(p)} ${p.units || ""}`].filter(Boolean).join("  |  ")),
    p.retest ? el("p", { cls: "note warn" }, `Retest needed: ${p.retest}`) : null,
    el("div", { cls: "hero-val-box" }, el("div", { cls: "card-sub" }, "Live value"), ui.value, ui.state),
    canCommand
      ? el("div", { cls: "stack-gap" }, el("div", { cls: "card-sub" }, "Command at priority 8"), field("When to release", ui.hold.row), ui.commands, ui.release)
      : ["AI"].includes(p.obj_type)
        ? el("label", { cls: "stack" }, `Your reading${p.units ? ` (${p.units})` : ""}${p.tolerance !== null ? `, within ${p.tolerance}` : ""}`, ui.measured)
        : el("p", { cls: "muted" }, "Change the real input and check that the live value follows."),
    ui.check,
    el("label", { cls: "stack" }, "Note", ui.note),
    el("div", { cls: "outcomes" }, outcome("Pass", "pass", "btn-ok"), outcome("Fail", "fail", "btn-danger"), outcome("N/A", "na", "")),
    last ? el("p", { cls: "muted" }, `Last: ${STATUS[last.outcome]} by ${last.initials}, ${new Date(last.ts).toLocaleString()}${last.note ? ` - ${last.note}` : ""}`) : null,
  ].filter(Boolean));
  ui.release.disabled = true;
  renderPoints();
  readPoint(me);
}

function showObject(me, obj) {
  const { ui, point } = me;
  if (!me.object) buildCommands(me, obj);
  me.object = obj;
  // Controllers send 32-bit reals, so 72.4 arrives as 72.4000015
  if (["AI", "AO", "AV"].includes(point.obj_type) && typeof obj.present_value === "number") {
    obj.present_value = Number(obj.present_value.toPrecision(7));
    ui.value.textContent = `${obj.present_value} ${obj.unit_name && obj.unit_name !== "no-units" ? obj.unit_name : ""}`;
  } else ui.value.textContent = obj.display_value || String(obj.present_value);
  const parts = [];
  if (obj.status_flags?.fault) parts.push("in fault");
  if (obj.out_of_service) parts.push("out of service");
  if (obj.active_priority) parts.push(`controlled at priority ${obj.active_priority}`);
  if (obj.ours) parts.push(`overridden by you${obj.left !== null ? `, released in ${timeLeft(obj.left, "")}` : ""}`);
  ui.state.textContent = parts.join(", ") || (job.command_types.includes(point.obj_type) ? "in automatic control" : "");
  ui.release.disabled = obj.priority_8 === null;
  ui.release.classList.toggle("btn-held", obj.ours);
}

function buildCommands(me, obj) {
  const p = me.point;
  if (!job.command_types.includes(p.obj_type)) return;
  const send = (label, value) => button(label, ev => busy(ev.target, () => command(me, value)), "big");
  const prop = id => obj.properties.find(x => x.id === id)?.value;
  let items, other = null;
  if (["BO", "BV"].includes(p.obj_type)) {
    items = [send(prop(46) || "Off", 0), send(prop(4) || "On", 1)]; // inactive-text, active-text
  } else if (["MSO", "MSV"].includes(p.obj_type)) {
    const names = prop(110); // state-text
    items = Array.isArray(names) ? names.map((n, i) => send(n, i + 1)) : [];
  } else {
    items = p.min !== null && p.max !== null
      ? [0, 0.25, 0.5, 0.75, 1].map(f => { const v = +(p.min + (p.max - p.min) * f).toFixed(2); return send(String(v), v); }) : [];
  }
  if (!["BO", "BV"].includes(p.obj_type)) {
    const inp = el("input", { type: "number", step: "any", ariaLabel: "Other value", placeholder: "Other" });
    other = el("div", { cls: "cmd-other" }, inp, button("Send", ev => busy(ev.target, async () => {
      if (inp.value === "") throw new Error("Enter a value to send");
      await command(me, Number(inp.value));
    }), "big"));
  }
  me.ui.commands.replaceChildren(...[items.length ? el("div", { cls: "cmd-grid" }, ...items) : null, other].filter(Boolean));
}

const target = me => ({ point: me.point.id, address: me.point.address });

async function readPoint(me) {
  clearTimeout(pollTimer);
  if (cur !== me) return;
  if (!me.working && !document.hidden) {
    me.working = true;
    const asked = me.ui.measured.value;
    try {
      const r = await jobPost("point/read", { ...target(me), measured: asked });
      if (cur !== me) return;
      showObject(me, r.object);
      showCheck(me, r.check);
    } catch (e) {
      if (cur !== me) return;
      me.object = null; // never save a stale value with a result
      me.ui.value.textContent = "No reading";
      me.ui.state.textContent = e.message;
      me.ui.release.disabled = true;
      me.ui.check.textContent = "";
      me.ui.check.className = "";
    } finally { me.working = false; }
    if (asked !== me.ui.measured.value) return void readPoint(me);
  }
  clearTimeout(pollTimer);
  pollTimer = setTimeout(() => readPoint(me), 3000);
}

function showCheck(me, check) {
  me.ui.check.textContent = check.detail ? (check.ok === null ? "" : check.ok ? "Looks right: " : "Check this: ") + check.detail : "";
  me.ui.check.className = check.detail ? `note ${check.ok === null ? "" : check.ok ? "ok" : "warn"}` : "";
}

// Wait for the current read, then hold polling off while a command runs
async function exclusive(me, action) {
  while (me.working) await new Promise(r => setTimeout(r, 50));
  me.working = true;
  try { return await action(); } finally { me.working = false; refreshOverrides(); }
}

async function withConfirm(path, body) {
  const r = await jobPost(path, body);
  if (!r.confirm) return r;
  if (!confirm(r.confirm)) return null;
  return jobPost(path, { ...body, confirm: true });
}

async function command(me, value) {
  const minutes = me.ui.hold.minutes();
  me.ui.state.textContent = "Sending...";
  const r = await exclusive(me, () => withConfirm("point/command", { ...target(me), value, minutes }));
  if (cur !== me) return;
  if (r) {
    me.commanded = r.commanded;
    showObject(me, r.object);
    if (r.warning) toast(r.warning, "warn");
  }
  readPoint(me);
}

function release(me) {
  return busy(me.ui.release, async () => {
    const r = await exclusive(me, () => withConfirm("point/release", target(me)));
    if (r) toast("Released to automatic control", "ok");
    if (cur !== me) return;
    if (r) showObject(me, r.object);
    readPoint(me);
  }).then(() => { if (cur === me) me.ui.release.disabled = !me.object || me.object.priority_8 === null; });
}

async function saveResult(me, outcome) {
  const initials = $("initials").value.trim();
  if (!initials) { $("initials").focus(); throw new Error("Enter your initials at the top first"); }
  if (outcome === "fail" && !me.ui.note.value.trim()) { me.ui.note.focus(); throw new Error("Add a note saying what failed"); }
  if (outcome === "pass" && me.point.address && !me.object && !confirm("There is no live reading for this point. Pass it anyway?")) return;
  await jobPost("result", {
    ...target(me), outcome, initials, note: me.ui.note.value,
    value: me.object?.present_value ?? null, commanded: me.commanded,
    measured: me.ui.measured.value === "" ? null : Number(me.ui.measured.value),
  });
  const order = job.points.filter(p => p.controller === me.point.controller).map(p => p.id);
  await refresh();
  if (cur !== me) return;
  const at = order.indexOf(me.point.id);
  const rest = [...order.slice(at + 1), ...order.slice(0, at)];
  const next = rest.map(id => job.points.find(p => p.id === id)).find(p => p && ["untested", "retest"].includes(p.status));
  if (next) openPoint(next);
  else { closePoint(); renderPoints(); toast(`${me.point.controller}: nothing left to do`, "ok"); }
}

// --- How long a command lasts ---
const HOLDS = [[2, "After 2 minutes"], [30, "After 30 minutes"], [60, "After 1 hour"], [120, "After 2 hours"], [480, "After 8 hours"]];
const holdChoice = {}; // kept while the page is open, and always on screen next to the command
function holdPicker(key, start) {
  const saved = holdChoice[key] ??= { pick: String(start), other: "" };
  const other = el("input", { type: "number", min: 1, max: 480, value: saved.other, placeholder: "Minutes", ariaLabel: "Minutes until release", oninput: () => { saved.other = other.value; } });
  const pick = el("select", { ariaLabel: "When to release", onchange: () => { saved.pick = pick.value; other.hidden = pick.value !== "other"; if (!other.hidden) other.focus(); } },
    start === "" ? el("option", { value: "" }, "When I release it") : null,
    ...HOLDS.map(([v, words]) => el("option", { value: String(v) }, words)), el("option", { value: "other" }, "After (minutes)"));
  pick.value = saved.pick;
  other.hidden = saved.pick !== "other";
  return {
    row: el("div", { cls: "hold-pick" }, pick, other),
    minutes: () => {
      if (pick.value !== "other") return pick.value === "" ? null : Number(pick.value);
      if (!(other.value >= 1 && other.value <= 480)) { other.focus(); throw new Error("Release after 1 to 480 minutes"); }
      return Number(other.value);
    },
  };
}
const minuteWords = m => m >= 60 && m % 60 === 0 ? `${m / 60} hour${m === 60 ? "" : "s"}` : `${m} minute${m === 1 ? "" : "s"}`;
const timeLeft = (s, end = " left") => `${s > 5400 ? `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min` : s > 90 ? `${Math.ceil(s / 60)} min` : `${s} s`}${end}`;

// --- Overrides ---
let overrides = [], overrideTimer = 0;
async function refreshOverrides() {
  clearTimeout(overrideTimer);
  try {
    const r = await getJson("/api/ledger");
    overrides = r.active;
    $("override-bar").hidden = !overrides.length;
    // Commanding a point twice makes two ledger entries for one override
    const points = new Set(overrides.map(e => [e.transport, e.link, e.target, e.port, e.dnet, e.dadr, e.type_name, e.instance].join("|"))).size;
    $("override-text").textContent = `${points} point${points === 1 ? "" : "s"} still overridden by BACnetTools`;
    const timed = overrides.filter(e => e.left !== null), late = timed.find(e => e.release_error);
    if (timed.length) {
      $("override-text").textContent += late ? `. ${late.target} ${late.type_name},${late.instance} could not be released yet, still trying: ${late.release_error}`
        : `, next release in ${timeLeft(Math.min(...timed.map(e => e.left)), "")}`;
      clearTimeout(overrideTimer);
      overrideTimer = setTimeout(refreshOverrides, 3000);
    }
  } catch { /* the next refresh tries again */ }
}
$("release-all").onclick = ev => busy(ev.target, async () => {
  await refreshOverrides();
  const list = overrides.map(e => `${e.target} ${e.type_name},${e.instance} = ${e.new_value}${e.this_session ? "" : "  (earlier session)"}`);
  const old = overrides.some(e => !e.this_session) ? "\n\nSome are from an earlier session. Make sure this computer is at the same site." : "";
  if (!overrides.length || !confirm(`Release ${list.length} override(s)?\n\n${list.slice(0, 15).join("\n")}${list.length > 15 ? `\n...and ${list.length - 15} more` : ""}${old}`)) return;
  if (run.running || hold.running || vavRun.running) toast("Stopping what is running first...");
  const r = await post("/api/ledger/release-all", { ids: overrides.map(e => e.id) });
  if (r.failed.length) toast(`${r.failed.length} could not be released: ${r.failed[0].error}`, "err");
  else toast(`Released ${r.released.length}`, "ok");
  await refreshOverrides();
  if (cur) readPoint(cur);
  if (boxView) readBox(boxView);
  await freshReport();
});

// --- Points list ---
function renderList() {
  $("list-rev").textContent = job.revision ? `revision ${job.revision}, ${job.points.length} points` : "";
  const q = $("list-search").value.trim().toLowerCase();
  const rows = job.points.filter(p => !q || `${p.controller} ${p.name} ${p.address} ${p.description || ""}`.toLowerCase().includes(q));
  const shown = rows.slice(0, 500);
  $("list-rows").replaceChildren(...shown.map(p => el("tr", {},
    ...[p.controller, p.name, p.address, p.units || "", rangeText(p), p.tolerance ?? "", p.description || ""].map(v => el("td", {}, String(v))),
    el("td", {}, pill(p.status)),
    el("td", {}, button("Edit", () => editPoint(p))))));
  if (rows.length > shown.length) $("list-rows").append(el("tr", {}, el("td", { colSpan: 9, cls: "muted" }, `${rows.length - shown.length} more. Search to narrow the list.`)));
  $("revisions").replaceChildren(...job.revisions.map(r => el("details", {},
    el("summary", {}, `Revision ${r.rev}: ${r.label}, ${new Date(r.ts).toLocaleString()} (${countText(r.counts)})`), changeTable(r.changes))));
}
$("list-search").oninput = renderList;

const countText = c => [["added", "added"], ["changed", "changed"], ["removed", "removed"], ["restored", "restored"], ["retest", "to retest"]]
  .filter(([k]) => c[k]).map(([k, label]) => `${c[k]} ${label}`).join(", ") || "no changes";

function changeTable(changes) {
  const text = v => v === null || v === undefined || v === "" ? "blank" : String(v);
  return el("div", { cls: "table-wrapper change-table" }, el("table", {}, el("tbody", {}, ...changes.slice(0, 200).map(c => el("tr", {},
    el("td", {}, el("span", { cls: `pill ${{ added: "ok", removed: "critical", restored: "info", changed: "info" }[c.kind]}` }, c.kind)),
    el("td", {}, `${c.controller} / ${c.name}`),
    el("td", {}, c.diffs.map(d => `${d.field}: ${text(d.before)} to ${text(d.after)}`).join("; ") || c.address),
    el("td", {}, c.retest ? el("span", { cls: "pill warn" }, "retest") : c.kind === "removed" && c.tested ? "results kept on file" : ""))))),
  changes.length > 200 ? el("p", { cls: "muted" }, `${changes.length - 200} more not shown`) : null);
}

$("import-file").onchange = async ev => {
  const file = ev.target.files[0];
  if (!file) return;
  ev.target.value = "";
  if (/\.xls[xmb]?$/i.test(file.name)) { toast("In Excel, save as CSV or paste the cells here", "err"); return; }
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text;
  if (bytes[0] === 0xff && bytes[1] === 0xfe) text = new TextDecoder("utf-16le").decode(bytes);
  else {
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
    catch { text = new TextDecoder("windows-1252").decode(bytes); } // Excel's plain "CSV"
  }
  $("import-text").value = text;
  importLabel = file.name;
  $("import-preview").click();
};
let importLabel = "";
$("import-text").oninput = () => { importLabel = ""; $("preview").replaceChildren(); };
$("import-preview").onclick = ev => busy(ev.target, () => preview({}));

async function preview(options) {
  const body = { text: $("import-text").value, ...options };
  const r = await jobPost("points/preview", body);
  const redo = extra => preview({ ...options, header_row: r.header_row, mapping, ...extra }).catch(e => toast(e.message, "err"));
  const mapping = { ...r.mapping };
  const columns = el("div", { cls: "form-grid" }, ...r.fields.map(f => {
    const sel = el("select", {}, el("option", { value: "" }, "(not in list)"), ...r.headers.map((h, i) => el("option", { value: i }, h || `column ${i + 1}`)));
    sel.value = mapping[f.field] ?? "";
    sel.onchange = () => { if (sel.value === "") delete mapping[f.field]; else mapping[f.field] = Number(sel.value); redo({}); };
    return el("label", {}, f.title, sel);
  }));
  const headerRow = el("input", { type: "number", min: 1, value: r.header_row + 1, onchange: ev => preview({ ...options, header_row: Math.max(0, ev.target.value - 1), mapping: undefined }).catch(e => toast(e.message, "err")) });
  const oneCtrl = el("input", { type: "text", value: options.controller || "", onchange: ev => redo({ controller: ev.target.value }) });
  const check = (label, key) => el("label", {}, el("input", { type: "checkbox", checked: Boolean(options[key]), onchange: ev => redo({ [key]: ev.target.checked }) }), " " + label);
  const list = (title, items, cls) => items.length ? el("div", { cls: `note ${cls}` }, el("b", {}, title), el("ul", {}, ...items.slice(0, 20).map(t => el("li", {}, t))), items.length > 20 ? `and ${items.length - 20} more` : null) : null;
  const apply = button("Apply changes", ev => busy(ev.target, async () => {
    const done = await jobPost("points/apply", {
      ...body, header_row: r.header_row, mapping, revision: r.plan.revision, label: importLabel ? `Imported ${importLabel}` : "Pasted list",
    });
    $("import-text").value = "";
    $("preview").replaceChildren();
    $("import-box").open = false;
    closePoint();
    await refresh();
    toast(`List updated: ${countText(done.counts)}`, "ok");
  }), "btn-primary big");
  const nothing = !r.plan || r.errors.length > 0 || !r.count || !r.plan.changes.length;
  apply.disabled = nothing;
  $("preview").replaceChildren(...[
    el("details", { open: !r.plan, cls: "adv-box" }, el("summary", {}, "Columns"), columns,
      el("div", { cls: "form-grid" }, el("label", {}, "Title row", headerRow), !("controller" in mapping) && el("label", {}, "Controller for the whole list", oneCtrl))),
    list(r.plan ? "Fix these rows, then preview again" : "Choose the columns", r.errors, "bad"),
    list("Worth checking", r.warnings, "warn"),
    ...(r.plan ? [
      el("h3", {}, `${r.count} points read: ${countText(r.plan.counts)}`),
      r.plan.kept_controllers.length ? el("p", {}, `Not in this list, so left alone: ${r.plan.kept_controllers.join(", ")}`) : null,
      check("This is the whole job: remove controllers that are not in it", "remove_unlisted_controllers"),
      check("Retest renamed points too", "retest_renamed"),
      changeTable(r.plan.changes),
    ] : []),
    apply,
  ].filter(Boolean));
}

// --- Dialogs ---
function openDialog(title, body, actions, cancel = "Cancel") {
  $("dlg-form").replaceChildren(el("h2", {}, title), ...body,
    el("div", { cls: "dlg-actions" }, button(cancel, () => $("dlg").close()), ...actions));
  $("dlg-form").onsubmit = ev => { ev.preventDefault(); $("dlg-form").querySelector(".btn-primary")?.click(); };
  $("dlg").showModal();
}

const EDIT_FIELDS = [
  ["controller", "Controller"], ["name", "Point name"], ["description", "Description"], ["device_instance", "Device instance"],
  ["obj_type", "Object type (AI, AO, AV, BI, BO, BV, MSV)"], ["instance", "Instance"], ["units", "Units"],
  ["min", "Min"], ["max", "Max"], ["tolerance", "Tolerance"],
];
function editPoint(p) {
  const inputs = Object.fromEntries(EDIT_FIELDS.map(([f]) => [f, el("input", { type: "text", value: p[f] ?? "" })]));
  const save = button("Save", ev => busy(ev.target, async () => {
    const r = await jobPost("points/edit", { id: p.id, fields: Object.fromEntries(EDIT_FIELDS.map(([f]) => [f, inputs[f].value])) });
    $("dlg").close();
    closePoint();
    await refresh();
    toast(r.retest ? "Saved. This point now needs a retest" : "Saved", r.retest ? "warn" : "ok");
  }), "btn-primary");
  const remove = p.id && button("Remove", ev => busy(ev.target, async () => {
    if (!confirm(`Remove ${p.name} from the list? Its results stay in the job file.`)) return;
    await jobPost("points/remove", { ids: [p.id] });
    $("dlg").close();
    closePoint();
    await refresh();
  }));
  openDialog(p.id ? "Edit point" : "Add a point", [el("div", { cls: "form-grid" }, ...EDIT_FIELDS.map(([f, label]) => el("label", {}, label, inputs[f])))], [remove, save].filter(Boolean));
}
$("add-point").onclick = () => editPoint({ controller: ctrl || "", device_instance: job.controllers.find(c => c.name === ctrl)?.device_instance });
$("copy-ctrl").onclick = () => {
  if (!job.controllers.length) { toast("Import or add points first", "err"); return; }
  const source = el("select", {}, ...job.controllers.map(c => el("option", {}, c.name)));
  source.value = ctrl;
  const targets = el("textarea", { rows: 7, placeholder: "VAV-2, 1002\nVAV-3, 1003" });
  openDialog("Copy a controller's points", [
    el("label", { cls: "stack" }, "Copy from", source),
    el("label", { cls: "stack" }, "New controllers, one per line, with device instance if you know it", targets),
  ], [button("Copy", ev => busy(ev.target, async () => {
    const r = await jobPost("points/copy", { source: source.value, targets: targets.value });
    $("dlg").close();
    await refresh();
    toast(`${r.counts.added} points added`, "ok");
  }), "btn-primary")]);
};

// --- Controllers ---
let devices = [];
const where = d => `${d.ip}:${d.port}` + (d.snet ?? d.dnet ? ` net ${d.snet ?? d.dnet}, station ${d.sadr ?? d.dadr}` : "");
function renderControllers() {
  $("ctrl-rows").replaceChildren(...job.controllers.map(c => el("tr", {},
    el("td", {}, el("b", {}, c.name)), el("td", {}, String(c.device_instance ?? c.binding?.device_instance ?? "")),
    el("td", {}, c.binding ? where(c.binding) : el("span", { cls: "pill warn" }, "not found yet")),
    ...deviceCells(c),
    el("td", { cls: "actions-cell" }, button(c.binding ? "Change" : "Link by hand", () => linkController(c)),
      c.binding && button("Compare with list", ev => busy(ev.target, () => compareController(c.name))),
      c.binding && button("Restart", ev => busy(ev.target, () => restartController(c.name)))))));
}

// Restart: the controller says if it wants a password, so nobody is asked for one that is not needed
async function restartController(name, password) {
  const r = await jobPost("controllers/restart", { controller: name, confirm: password !== undefined, password });
  if (r.confirm) {
    openDialog(`Restart ${name}?`, [el("p", { cls: "note warn" }, r.confirm)],
      [button("Restart", ev => busy(ev.target, () => restartController(name, "")), "btn-danger")]);
  } else if (r.password) {
    $("dlg").close();
    const input = el("input", { type: "password", autocomplete: "new-password", maxLength: 20 });
    openDialog(`Password for ${name}`, [
      el("p", {}, r.password), el("label", { cls: "stack" }, "BACnet password", input),
      el("p", { cls: "muted" }, "It is remembered until BACnetTools closes and never saved. BACnet usually sends it unencrypted, so other devices on the network may be able to see it."),
    ], [button("Restart", ev => busy(ev.target, async () => {
      if (!input.value) throw new Error("Enter the password");
      await restartController(name, input.value);
    }), "btn-primary")]);
    input.focus();
  } else {
    $("dlg").close();
    await watchRestart();
  }
}
let restartTimer = null;
async function watchRestart(quiet = false) {
  clearTimeout(restartTimer);
  const note = $("restart-note");
  let r;
  try { r = await getJson("/api/job/restart/status"); } catch { r = null; }
  if (r && !r.running) {
    if (!r.outcome || quiet) { note.hidden = true; return; }
    note.className = `note ${r.outcome === "back" ? "ok" : "warn"}`;
    note.textContent = r.text;
    toast(r.text, r.outcome === "back" ? "ok" : "warn");
    return;
  }
  note.hidden = false;
  note.className = "note warn";
  note.textContent = r ? `${r.controller} is restarting. Waiting for it to answer...` : "Lost contact with BACnetTools. Trying again...";
  restartTimer = setTimeout(watchRestart, 2000);
}
$("find-form").onsubmit = ev => {
  ev.preventDefault();
  busy($("find-btn"), async () => {
    $("find-status").textContent = "Searching...";
    try {
      const r = await jobPost("controllers/find", {
        bind: $("find-bind").value.trim(), broadcast: $("find-broadcast").value.trim(), bbmd: $("find-bbmd").value.trim(),
        port: $("find-port").value, target_port: $("find-port").value,
      });
      devices = r.devices;
      $("find-status").textContent = `Found ${devices.length} device(s), linked ${r.linked.length} of ${job.controllers.length} controllers.` +
        r.duplicates.map(d => ` ${d.name} was not linked: its device instance is used at ${d.addresses.join(" and ")}.`).join("");
      await refresh();
      renderFound();
    } catch (e) { $("find-status").textContent = ""; throw e; }
  });
};
function linkController(c) {
  const pick = el("select", {}, el("option", { value: "" }, devices.length ? "(enter the IP address below)" : "(search the network to list devices)"),
    ...devices.map((d, i) => el("option", { value: i }, `Device ${d.instance} at ${where(d)}, ${d.vendor}`)));
  const ip = el("input", { type: "text", placeholder: "192.168.1.20" });
  const port = el("input", { type: "number", placeholder: "47808" });
  openDialog(`Link ${c.name}`, [
    el("label", { cls: "stack" }, "Device found on the network", pick),
    el("div", { cls: "form-grid" }, el("label", {}, "or IP address", ip), el("label", {}, "UDP port", port)),
  ], [button("Link", ev => busy(ev.target, async () => {
    const d = pick.value === "" ? { ip: ip.value.trim(), port: port.value } : devices[Number(pick.value)];
    if (!d.ip) throw new Error("Choose a device or enter an IP address");
    await jobPost("controllers/bind", { controller: c.name, ...d });
    $("dlg").close();
    await refresh();
    toast(`${c.name} linked`, "ok");
  }), "btn-primary")]);
}

async function compareController(name) {
  const box = $("compare");
  box.hidden = false;
  box.replaceChildren(el("p", { cls: "muted" }, `Reading ${name}...`));
  let r;
  try { r = await jobPost("controllers/compare", { controller: name }); } catch (e) { box.hidden = true; throw e; }
  const fix = (label, fields, id) => button(label, ev => busy(ev.target, async () => {
    await jobPost("points/edit", { id, fields });
    await refresh();
    await compareController(name);
  }));
  const extraFields = row => ({ ...row.add, controller: name, device_instance: job.controllers.find(c => c.name === name)?.device_instance });
  box.replaceChildren(...[
    el("h2", {}, `${name}: ${r.matched} points match, ${r.rows.length} difference(s)`),
    r.complete ? null : el("p", { cls: "note warn" }, `The controller was only partly read. ${r.warnings.join("; ")}`),
    el("div", { cls: "table-wrapper" }, el("table", {}, el("tbody", {}, ...r.rows.map(row => el("tr", {},
      el("td", {}, el("span", { cls: `pill ${row.kind === "missing" ? "critical" : row.kind === "extra" ? "info" : "warn"}` }, row.kind)),
      el("td", {}, row.name), el("td", {}, row.address), el("td", {}, row.detail),
      el("td", {}, row.suggest ? fix(`Use ${row.suggest.obj_type}-${row.suggest.instance}`, row.suggest, row.id) : row.add ? fix("Add to list", extraFields(row)) : "")))))),
  ].filter(Boolean));
  box.scrollIntoView({ block: "nearest" });
}

// --- Functional tests ---
let testId = null;   // the test on screen
let draft = null;    // the test being edited; numbers stay as typed until it is saved
let picked = new Set();
let run = { running: false };
let runTimer = 0;

const currentTest = () => job.tests.find(t => t.id === testId);
const applies = t => t.controllers.filter(c => !c.problems.length || c.last);

function renderTests() {
  if (!currentTest() && !draft) testId = job.tests[0]?.id ?? null;
  $("test-list").replaceChildren(...job.tests.map(t => {
    const rows = applies(t), count = s => rows.filter(c => c.status === s).length;
    const bad = count("fail") + count("error"), done = count("pass") + count("na");
    return el("button", {
      type: "button", cls: `ctrl-item${t.id === testId ? " active" : ""}`,
      onclick: () => { if (draft && !confirm("Leave without saving this test?")) return; draft = null; testId = t.id; picked.clear(); renderTests(); },
    },
    el("span", { cls: "row-between" }, el("b", {}, t.name), el("span", {}, `${done}/${rows.length}`)),
    el("progress", { max: Math.max(1, rows.length), value: done, ariaLabel: `${t.name} progress` }),
    el("span", { cls: "muted" }, [bad ? `${bad} failed` : "", count("retest") ? `${count("retest")} retest` : ""].filter(Boolean).join(", ")));
  }));
  if (!job.tests.length) $("test-list").append(el("p", { cls: "pad muted" }, "No tests yet."));
  if (!draft) renderTestCard();
}

function renderTestCard() {
  const t = currentTest();
  if (!t) {
    $("test-card").replaceChildren(
      el("h2", {}, "Test how the equipment works"),
      el("p", { cls: "muted" }, "A test commands points, waits, checks readings and asks you questions. It uses point names, so one test runs on every controller that has those points. Everything it commands is released when it ends."),
      el("p", { cls: "muted" }, "Start from an example and change it to fit your sequence, or make your own with New test."),
      el("div", { cls: "row-gap" }, ...job.test_starters.map(s => button(s.name, () => editTest({ ...structuredClone(s), id: null })))));
    return;
  }
  const bound = new Set(job.controllers.filter(c => c.binding).map(c => c.name));
  const rows = applies(t), others = t.controllers.filter(c => !rows.includes(c));
  const canRun = c => !c.problems.length && bound.has(c.name);
  picked = new Set([...picked].filter(n => rows.some(c => c.name === n && canRun(c))));
  const runBtn = button("", ev => busy(ev.target, () => startRun(t, rows.map(c => c.name).filter(n => picked.has(n)))), "btn-primary big");
  const boxes = new Map(rows.map(c => [c.name, el("input", {
    type: "checkbox", checked: picked.has(c.name), disabled: !canRun(c), ariaLabel: `Run on ${c.name}`,
    onchange: ev => { if (ev.target.checked) picked.add(c.name); else picked.delete(c.name); update(); },
  })]));
  const update = () => {
    runBtn.textContent = picked.size > 1 ? `Run on ${picked.size} controllers` : picked.size ? `Run on ${[...picked][0]}` : "Choose controllers to run";
    runBtn.disabled = !picked.size || run.running;
    for (const [name, box] of boxes) box.checked = picked.has(name);
  };
  const pickAll = want => { picked = new Set(rows.filter(c => canRun(c) && want(c)).map(c => c.name)); update(); };
  $("test-card").replaceChildren(...[
    el("div", { cls: "row-between" }, el("h2", { cls: "point-name" }, t.name), el("div", { cls: "row-gap" },
      button("Edit", () => editTest(structuredClone(t))),
      button("Duplicate", () => editTest({ ...structuredClone(t), id: null, name: `${t.name} copy` })),
      button("Remove", ev => busy(ev.target, async () => {
        if (!confirm(`Remove ${t.name}? Its results stay in the job file.`)) return;
        await jobPost("test/remove", { id: t.id });
        testId = null;
        await refresh();
      })))),
    t.purpose ? el("p", { cls: "muted flat" }, t.purpose) : null,
    el("ol", { cls: "step-list" }, ...t.text.map(s => el("li", {}, s))),
    el("p", { cls: "muted flat" }, (t.keep_going ? "Carries on after a failed check." : "Stops at the first failed check.") + " Releases everything it commanded when it ends."),
    rows.length ? el("div", { cls: "row-between" }, runBtn, el("div", { cls: "row-gap" },
      button("Select all", () => pickAll(() => true)), button("Select not passed", () => pickAll(c => !["pass", "na"].includes(c.status))), button("Clear", () => pickAll(() => false)))) : null,
    rows.length ? el("div", { cls: "table-wrapper" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["", "Controller", "Status", "Last run", ""].map(x => el("th", {}, x)))),
      el("tbody", {}, ...rows.map(c => el("tr", {},
        el("td", {}, boxes.get(c.name)), el("td", {}, el("b", {}, c.name)), el("td", {}, pill(c.status)),
        el("td", {}, c.problems.length ? `Cannot run now: ${c.problems.join("; ")}` : !bound.has(c.name) ? "Not found on the network yet"
          : c.last ? `${c.last.initials}, ${new Date(c.last.ts).toLocaleString()}${c.last.detail ? `. ${c.last.detail}` : ""}` : ""),
        el("td", { cls: "actions-cell" },
          button("Mark", () => markByHand(`${t.name} on ${c.name}`, "test/mark", { test: t.id, text: t.text, controller: c.name })),
          c.last && !c.last.manual && button("Steps", ev => busy(ev.target, () => showRun(c.last.id))))))))) : null,
    others.length ? el("details", { open: !rows.length }, el("summary", {}, `Does not fit ${others.length} controller(s)`),
      el("ul", {}, ...others.slice(0, 50).map(c => el("li", {}, `${c.name}: ${c.problems.join("; ")}`)))) : null,
  ].filter(Boolean));
  update();
}

// Give a test its result without running it. The server keeps the reason with it.
function markByHand(title, path, body) {
  const note = el("textarea", { rows: 3, maxLength: 1000, placeholder: "Such as: watched the damper stroke at the box" });
  const mark = (label, outcome, cls) => button(label, ev => busy(ev.target, async () => {
    const initials = $("initials").value.trim();
    if (!initials) throw new Error("Close this and enter your initials at the top first");
    if (!note.value.trim()) { note.focus(); throw new Error("Say how you checked it, or why it does not apply"); }
    await jobPost(path, { ...body, outcome, note: note.value, initials });
    $("dlg").close();
    toast("Marked by hand", "ok");
    await refresh();
  }), cls);
  openDialog(`Mark ${title}`, [
    el("p", { cls: "muted flat" }, "This records your own result without running the test. The report shows it was marked by hand."),
    el("label", { cls: "stack" }, "How you checked it, or why it does not apply", note),
  ], [mark("N/A", "na", ""), mark("Fail", "fail", "btn-danger"), mark("Pass", "pass", "btn-ok")]);
}

const stepRows = steps => el("ol", { cls: "step-list" }, ...steps.map(s => el("li", { cls: s.outcome || "waiting" },
  el("span", {}, s.text), s.outcome ? pill(s.outcome) : null, s.detail ? el("div", { cls: "muted" }, s.detail) : null)));

async function showRun(id) {
  const { run: r } = await getJson(`/api/job/test/run?job=${encodeURIComponent(job.job)}&run=${id}`);
  openDialog(`${r.name} on ${r.controller}`, [
    el("div", { cls: "row-gap" }, pill(r.outcome), el("span", { cls: "muted" }, `${r.initials}, ${new Date(r.ts).toLocaleString()}`)),
    r.unreleased.length ? el("p", { cls: "note bad" }, `Could not be released: ${r.unreleased.join(", ")}`) : null,
    stepRows(r.steps),
  ].filter(Boolean), [], "Close");
}

async function startRun(t, controllers) {
  const initials = $("initials").value.trim();
  if (!initials) { $("initials").focus(); throw new Error("Enter your initials at the top first"); }
  const points = [...new Set(t.steps.filter(s => s.action === "set").map(s => s.point.replace("{controller}", "")).map(s => s.trim()))];
  const where = controllers.length > 1 ? `${controllers.length} controllers, one at a time` : controllers[0];
  if (points.length && !confirm(`${t.name} will command ${points.join(", ")} on ${where}.\n\nMake sure the equipment is safe to move. Start now?`)) return;
  showProgress(await jobPost("test/start", { test: t.id, text: t.text, controllers, initials }));
  $("run-card").scrollIntoView({ block: "nearest" });
}

// Follow a run. The server runs it, so it carries on if this page is closed.
async function pollRun() {
  clearTimeout(runTimer);
  try { showProgress(await getJson("/api/job/test/status")); }
  catch { runTimer = setTimeout(pollRun, 3000); }
}

let shownAsk = null;
function showProgress(s) {
  clearTimeout(runTimer);
  const was = run;
  run = s;
  const here = job && s.job === job.job;
  $("run-bar").hidden = !s.running;
  $("run-show").hidden = !here;
  if (s.running) {
    const of = s.total > 1 ? ` (${s.finished.length + 1} of ${s.total})` : "";
    $("run-text").textContent = s.stopping ? `Stopping ${s.name} and releasing its points...` : s.ask ? `${s.name} on ${s.controller} needs an answer` : `Running ${s.name} on ${s.controller}${of}`;
    $("run-stop").disabled = s.stopping;
    runTimer = setTimeout(pollRun, 700);
  }
  if (!here) return;
  $("run-card").hidden = !s.running && !was.running && $("run-card").hidden;
  if (!$("run-card").children.length) {
    $("run-card").append(el("div", { id: "run-head" }), el("div", { id: "run-ask" }), el("div", { id: "run-steps" }));
  }
  const left = s.running && s.left !== null && !s.ask ? `, up to ${s.left} s left` : "";
  $("run-head").replaceChildren(el("div", { cls: "row-between" },
    el("h2", {}, `${s.name} on ${s.controller}`),
    s.running ? el("span", { cls: "muted" }, `Step ${s.current + 1} of ${s.steps.length}${left}`) : button("Close", () => { $("run-card").hidden = true; })),
  ...(s.finished || []).filter(f => s.total > 1 || !s.running).map(f => el("p", { cls: `note ${f.outcome === "pass" ? "ok" : "bad"}` }, `${f.controller}: ${STATUS[f.outcome]}${f.detail ? `. ${f.detail}` : ""}`)),
  ...(s.error ? [el("p", { cls: "note bad" }, s.error)] : []));
  $("run-steps").replaceChildren(stepRows(s.steps));
  if (s.running) $("run-steps").querySelectorAll("li")[s.current]?.classList.add("now");
  if ((s.ask?.id ?? null) !== shownAsk) { // rebuilt only for a new question, so a note being typed is kept
    shownAsk = s.ask?.id ?? null;
    $("run-ask").replaceChildren(...(s.ask ? [askBox(s.ask)] : []));
  }
  if (was.running && !s.running) {
    const failed = s.finished.filter(f => f.outcome !== "pass").length;
    const stuck = s.finished.some(f => f.unreleased.length);
    toast(stuck ? "A point could not be released. Use Release all" : failed ? `${s.name}: ${failed} did not pass` : `${s.name}: passed`, stuck || failed ? "err" : "ok");
    refresh().catch(e => toast(e.message, "err"));
  } else if (!was.running && s.running) renderTestCardUnlessEditing();
  if (s.running) refreshOverrides();
}
const renderTestCardUnlessEditing = () => { if (!draft) renderTestCard(); };

function askBox(ask) {
  const note = el("input", { type: "text", maxLength: 500, placeholder: "Note (optional)", ariaLabel: "Note" });
  const send = ok => ev => busy(ev.target, async () => { await jobPost("test/answer", { ask: ask.id, ok, note: note.value }); await pollRun(); });
  return el("div", { cls: "note warn stack-gap" }, el("b", { cls: "question" }, ask.question), note,
    el("div", { cls: "row-gap" }, button("Yes", send(true), "btn-ok big"), button("No", send(false), "btn-danger big")));
}

$("run-stop").onclick = ev => busy(ev.target, async () => { showProgress(await post("/api/job/test/stop", {})); });
$("run-show").onclick = () => { showTab("tests"); $("run-card").hidden = false; $("run-card").scrollIntoView({ block: "nearest" }); };
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollRun(); });

// Editing a test
$("new-test").onclick = () => editTest({ id: null, name: "", purpose: "", keep_going: false, steps: [{ action: "set" }, { action: "check", op: "between" }] });
$("copy-tests").onclick = ev => busy(ev.target, async () => {
  const jobs = (await getJson("/api/jobs")).jobs.filter(j => j.job.toLowerCase() !== job.job.toLowerCase() && !j.error);
  if (!jobs.length) throw new Error("There is no other job to copy from");
  const pick = el("select", {}, ...jobs.map(j => el("option", { value: j.job }, j.name)));
  openDialog("Copy tests from another job", [el("label", { cls: "stack" }, "Job", pick)], [button("Copy", e2 => busy(e2.target, async () => {
    const r = await jobPost("test/copy", { source: pick.value });
    $("dlg").close();
    await refresh();
    toast(`${r.copied.length} test(s) copied${r.skipped.length ? `, ${r.skipped.length} already here` : ""}`, r.copied.length ? "ok" : "warn");
  }), "btn-primary")]);
});

function editTest(t) {
  if (draft && !confirm("Leave without saving this test?")) return;
  draft = t;
  // A name such as "VAV-1 Damper" is offered as "{controller} Damper", so the test fits every VAV
  const names = new Set(job.points.map(p => p.name.replace(p.controller, "{controller}")));
  $("point-names").replaceChildren(...[...names].slice(0, 1000).map(n => el("option", { value: n })));
  renderEditor();
  $("test-card").scrollIntoView({ block: "nearest" });
}

function renderEditor() {
  const field = (obj, key, props = {}) => el("input", { type: "text", value: obj[key] ?? "", oninput: ev => { obj[key] = ev.target.value; }, ...props });
  const choose = (obj, key, options) => el("select", { ariaLabel: key === "op" ? "Check" : "Step", onchange: ev => { obj[key] = ev.target.value; renderEditor(); } },
    ...options.map(([v, label]) => el("option", { value: v, selected: v === obj[key] }, label)));
  const num = (s, key, label) => field(s, key, { inputMode: "decimal", size: 7, ariaLabel: label, placeholder: label });
  const point = s => { const i = field(s, "point", { placeholder: "Point name", ariaLabel: "Point name", size: 22 }); i.setAttribute("list", "point-names"); return i; };
  const parts = s => {
    if (s.action === "wait") return [num(s, "seconds", "Seconds"), "seconds"];
    if (s.action === "ask") return [field(s, "question", { placeholder: "Question to answer yes or no", ariaLabel: "Question", cls: "grow", size: 40 })];
    if (s.action === "set") return [point(s), "to", num(s, "value", "Value")];
    if (s.action !== "check") return [point(s)];
    s.op ||= "between";
    return [point(s), choose(s, "op", Object.entries(job.test_checks).map(([k, c]) => [k, c.title])), num(s, "value", job.test_checks[s.op].values === 2 ? "Low" : "Value"),
      ...(job.test_checks[s.op].values === 2 ? ["and", num(s, "high", "High")] : []), "within", num(s, "within", "0"), "seconds"];
  };
  const move = (i, by) => { const [s] = draft.steps.splice(i, 1); draft.steps.splice(i + by, 0, s); renderEditor(); };
  const small = (label, title, onclick, disabled = false) => el("button", { type: "button", cls: "btn-icon", title, ariaLabel: title, onclick, disabled }, label);
  const d = draft;
  const examples = d.id === null && !d.name && el("div", { cls: "row-gap" }, el("span", { cls: "muted" }, "Start from an example:"),
    ...job.test_starters.map(s => button(s.name, () => { draft = null; editTest({ ...structuredClone(s), id: null }); })));
  $("test-card").replaceChildren(
    el("h2", {}, d.id === null ? "New test" : "Edit test"), ...(examples ? [examples] : []),
    el("div", { cls: "form-grid" }, el("label", {}, "Name", field(d, "name", { maxLength: 80 })), el("label", {}, "What it proves (optional)", field(d, "purpose", { maxLength: 500 }))),
    el("ol", { cls: "step-edit" }, ...d.steps.map((s, i) => el("li", {},
      el("div", { cls: "row-gap grow" }, choose(s, "action", Object.entries(job.test_actions)), ...parts(s)),
      el("div", { cls: "step-tools" }, small("\u2191", "Move up", () => move(i, -1), i === 0), small("\u2193", "Move down", () => move(i, 1), i === d.steps.length - 1),
        small("\u00d7", "Remove step", () => { d.steps.splice(i, 1); renderEditor(); }))))),
    el("div", {}, button("Add a step", () => { d.steps.push({ action: "check", op: "between" }); renderEditor(); })),
    el("label", {}, el("input", { type: "checkbox", checked: d.keep_going, onchange: ev => { d.keep_going = ev.target.checked; } }), " Carry on after a failed check"),
    el("p", { cls: "muted flat" }, "Everything the test commands is released when it ends. A check passes as soon as it is true, and fails if it is still not true when its time is up. To check a rise or fall, record the reading first."),
    el("div", { cls: "row-gap" }, button("Save test", ev => busy(ev.target, async () => {
      const old = d.id !== null && job.tests.find(t => t.id === d.id);
      const r = await jobPost("test/save", { id: d.id, test: d });
      draft = null;
      testId = r.id;
      await refresh();
      const now = currentTest();
      const redo = old && now.controllers.some((c, i) => c.status === "retest" && old.controllers[i]?.status !== "retest");
      toast(redo ? "Saved. Controllers already tested now need a retest" : "Saved", redo ? "warn" : "ok");
    }), "btn-primary big"), button("Cancel", () => { draft = null; renderTests(); }, "big")));
}

// --- Start, once the other scripts have loaded too ---
document.addEventListener("DOMContentLoaded", async () => {
  const slug = new URLSearchParams(location.search).get("job");
  refreshOverrides();
  try { if (slug) await openJob(slug); else await showJobs(); }
  catch (e) { toast(e.message, "err"); await showJobs(); }
  pollRun();
  pollRecording();
  pollHold();
  pollVav();
});
