"use strict";
// Point checkout page. All rules live on the server (pointlist.py, job_api.py).

const $ = id => document.getElementById(id);
const STATUS = { untested: "To do", pass: "Pass", fail: "Fail", na: "N/A", retest: "Retest" };
const STATUS_PILL = { untested: "info", pass: "ok", fail: "critical", na: "info", retest: "warn" };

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
  $("tabs").hidden = $("change-job").hidden = true;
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
  for (const [id, path] of [["dl-results", "results"], ["dl-history", "history"], ["dl-points", "points"]]) {
    $(id).href = `/api/job/${path}.csv?job=${encodeURIComponent(slug)}`;
  }
  ctrl = null;
  closePoint();
  showTab(job.points.length ? "checkout" : "list");
  if (!job.points.length) $("import-box").open = true;
  render();
}

async function reload(slug = job.job) {
  job = await getJson(`/api/job?job=${encodeURIComponent(slug)}`);
}
async function refresh() { await reload(); render(); refreshOverrides(); }

function showTab(name) {
  for (const t of ["jobs", "checkout", "list", "controllers"]) $("tab-" + t).hidden = t !== name;
  for (const b of $("tabs").children) {
    if (b.dataset.tab === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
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
    commands: el("div", { cls: "cmd-grid" }),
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
      ? el("div", { cls: "stack-gap" }, el("div", { cls: "card-sub" }, "Command at priority 8"), ui.commands, ui.release)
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
  if (obj.ours) parts.push("overridden by you");
  ui.state.textContent = parts.join(", ") || (job.command_types.includes(point.obj_type) ? "in automatic control" : "");
  ui.release.disabled = obj.priority_8 === null;
  ui.release.classList.toggle("btn-danger", obj.ours);
}

function buildCommands(me, obj) {
  const p = me.point;
  if (!job.command_types.includes(p.obj_type)) return;
  const send = (label, value) => button(label, ev => busy(ev.target, () => command(me, value)), "big");
  const prop = id => obj.properties.find(x => x.id === id)?.value;
  let items;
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
    items.push(inp, button("Send", ev => busy(ev.target, async () => {
      if (inp.value === "") throw new Error("Enter a value to send");
      await command(me, Number(inp.value));
    }), "big"));
  }
  me.ui.commands.replaceChildren(...items);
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
  me.ui.state.textContent = "Sending...";
  const r = await exclusive(me, () => withConfirm("point/command", { ...target(me), value }));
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

// --- Overrides ---
let overrides = [];
async function refreshOverrides() {
  try {
    const r = await getJson("/api/ledger");
    overrides = r.active;
    $("override-bar").hidden = !overrides.length;
    $("override-text").textContent = `${overrides.length} point(s) still overridden by BACnetTools`;
  } catch { /* the next refresh tries again */ }
}
$("release-all").onclick = ev => busy(ev.target, async () => {
  await refreshOverrides();
  const list = overrides.map(e => `${e.target} ${e.type_name},${e.instance} = ${e.new_value}${e.this_session ? "" : "  (earlier session)"}`);
  const old = overrides.some(e => !e.this_session) ? "\n\nSome are from an earlier session. Make sure this computer is at the same site." : "";
  if (!overrides.length || !confirm(`Release ${list.length} override(s)?\n\n${list.slice(0, 15).join("\n")}${list.length > 15 ? `\n...and ${list.length - 15} more` : ""}${old}`)) return;
  const r = await post("/api/ledger/release-all", { ids: overrides.map(e => e.id) });
  if (r.failed.length) toast(`${r.failed.length} could not be released: ${r.failed[0].error}`, "err");
  else toast(`Released ${r.released.length}`, "ok");
  await refreshOverrides();
  if (cur) readPoint(cur);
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
function openDialog(title, body, actions) {
  $("dlg-form").replaceChildren(el("h2", {}, title), ...body,
    el("div", { cls: "dlg-actions" }, button("Cancel", () => $("dlg").close()), ...actions));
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
    el("td", { cls: "row-gap" }, button(c.binding ? "Change" : "Link by hand", () => linkController(c)),
      c.binding && button("Compare with list", ev => busy(ev.target, () => compareController(c.name)))))));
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

// --- Start ---
(async () => {
  const slug = new URLSearchParams(location.search).get("job");
  refreshOverrides();
  try { if (slug) await openJob(slug); else await showJobs(); }
  catch (e) { toast(e.message, "err"); await showJobs(); }
})();
