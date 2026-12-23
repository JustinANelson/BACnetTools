"use strict";
// Automatic VAV damper and reheat valve tests. Loaded after group.js. The rules are in vavtest.py.

let vavRun = { running: false, boxes: {} };
let vavTimer = 0;
let vavOn = new Set(); // ticked boxes
let vavCells = {}; // box name -> the cells that change while a test runs

function resetVav() {
  vavOn = new Set();
  $("vav-limits").replaceChildren();
}

const vavParts = () => Object.keys(job.vav.parts).filter(p => $(`vav-${p}`).checked);
const vavRow = (name, part) => job.vav.rows.find(r => r.controller === name && r.part === part);
const vavBoxes = () => [...new Set(job.vav.rows.map(r => r.controller))];
const isLinked = name => Boolean(job.controllers.find(c => c.name === name)?.binding);
const canTest = name => isLinked(name) && vavParts().some(p => !vavRow(name, p).problem);
const vavHere = () => job && vavRun.job === job.job;

function vavShown() {
  const q = $("vav-search").value.trim().toLowerCase();
  return vavBoxes().filter(n => !q || n.toLowerCase().includes(q));
}
const vavChosen = () => vavShown().filter(n => vavOn.has(n) && canTest(n));

function renderVav() {
  const { settings, limits } = job.vav;
  if (!$("vav-limits").children.length) { // built once, so a limit being typed is kept
    for (const p of Object.keys(job.vav.parts)) $(`vav-${p}`).checked = settings[p];
    $("vav-limits").replaceChildren(...Object.entries(limits).map(([key, [title, low, high]]) => field(title,
      el("input", { type: "number", step: "any", min: low, max: high, value: settings[key], id: `vav-set-${key}`, onchange: renderVavCount }))));
  }
  $("dl-vav").href = `/api/job/vav.csv?job=${encodeURIComponent(job.job)}`;
  renderVavTable();
}

function vavSettings() {
  const out = Object.fromEntries(Object.keys(job.vav.limits).map(k => [k, $(`vav-set-${k}`).value]));
  for (const p of Object.keys(job.vav.parts)) out[p] = $(`vav-${p}`).checked;
  return out;
}

function renderVavTable() {
  const parts = Object.entries(job.vav.parts), shown = vavShown();
  vavCells = {};
  $("vav-rows").replaceChildren(...shown.map(name => {
    const box = el("input", { type: "checkbox", checked: vavOn.has(name) && canTest(name), disabled: !canTest(name), ariaLabel: `Select ${name}`, onchange: ev => {
      if (ev.target.checked) vavOn.add(name); else vavOn.delete(name);
      renderVavCount();
    } });
    const now = vavCells[name] = el("div", { cls: "muted" });
    return el("tr", {}, el("td", {}, box), el("td", {}, el("b", {}, name), now), ...parts.map(([part, title]) => {
      const r = vavRow(name, part), last = r.last;
      const mark = button("Mark", () => markByHand(`${title.toLowerCase()} on ${name}`, "vav/mark", { controller: name, part }));
      if (!last) return el("td", {}, el("div", { cls: "row-between" }, r.problem ? el("span", { cls: "muted" }, r.problem) : pill("untested"), mark));
      return el("td", {}, el("div", { cls: "row-between" }, pill(r.status), mark), ...[last.detail, last.seen].filter(Boolean).map((text, i) => el("div", { cls: i || !last.detail ? "muted" : "" }, text)),
        el("div", { cls: "muted" }, `${last.initials}, ${new Date(last.ts).toLocaleString()}`));
    }));
  }));
  if (!shown.length) {
    $("vav-rows").append(el("tr", {}, el("td", { colSpan: 4, cls: "muted" }, vavBoxes().length ? "Nothing to show." : "No boxes with a damper or reheat valve. Use Match points to pick them.")));
  }
  renderVavCount();
}

function vavMinutes(names) { // the longest it can take, when nothing passes early
  const s = vavSettings(), on = vavParts();
  const each = names.map(n => (on.includes("damper") && !vavRow(n, "damper").problem ? 2 * s.stroke / 60 + Number(s.track_minutes) : 0) + (on.includes("reheat") && !vavRow(n, "reheat").problem ? 3 * s.minutes : 0));
  return Math.ceil(each.reduce((a, b) => a + b, 0) / Math.max(1, Math.min(s.at_once, names.length)));
}
function renderVavCount() {
  const chosen = vavChosen(), lost = vavBoxes().filter(n => !isLinked(n)).length;
  $("vav-count").textContent = `${chosen.length} selected` + (chosen.length ? `, up to ${vavMinutes(chosen)} min` : "") + (lost ? `, ${lost} not found on the network yet` : "");
  $("vav-go").textContent = `Test ${chosen.length} box${chosen.length === 1 ? "" : "es"}`;
  $("vav-go").disabled = !chosen.length || vavRun.running;
  $("vav-all").checked = chosen.length > 0 && chosen.length === vavShown().filter(canTest).length;
}
for (const id of ["vav-damper", "vav-reheat"]) $(id).onchange = renderVavTable;
$("vav-search").oninput = renderVavTable;
$("vav-all").onchange = ev => {
  for (const n of vavShown()) if (ev.target.checked) vavOn.add(n); else vavOn.delete(n);
  renderVavTable();
};
$("vav-todo").onclick = () => {
  vavOn = new Set(vavShown().filter(n => vavParts().some(p => !vavRow(n, p).problem && !["pass", "na"].includes(vavRow(n, p).status))));
  renderVavTable();
};
$("vav-tags").onclick = () => editTags();

$("vav-form").onsubmit = ev => {
  ev.preventDefault();
  busy($("vav-go"), async () => {
    const controllers = vavChosen(), settings = vavSettings(), on = vavParts();
    if (!confirm(`Test ${controllers.length} box(es), ${settings.at_once} at a time?\n\n`
      + `${on.includes("damper") ? "Each damper is driven fully open, then closed. " : ""}${on.includes("reheat") ? "Each reheat valve is opened with air flowing until the discharge air warms up. " : ""}Everything is released afterwards.\n\n`
      + `Check first that the air handler is running${on.includes("reheat") ? ", heat is available," : ""} and nobody is working on these boxes.`)) return;
    showVav(await jobPost("vav/start", { controllers, settings, initials: $("initials").value }));
  }).then(() => { if (job) renderVavCount(); });
};
$("vav-stop").onclick = ev => busy(ev.target, async () => { showVav(await post("/api/job/vav/stop", {})); });

// The server runs the tests, so they carry on if this page is closed
async function pollVav() {
  clearTimeout(vavTimer);
  try { showVav(await getJson("/api/job/vav/status")); }
  catch { vavTimer = setTimeout(pollVav, 3000); }
}
function showVav(s) {
  clearTimeout(vavTimer);
  const was = vavRun;
  vavRun = s;
  $("vav-bar").hidden = !s.running;
  if (s.running) {
    $("vav-text").textContent = s.stopping ? "Stopping VAV tests and releasing the boxes..." : `VAV tests: ${s.finished} of ${s.total} boxes finished`;
    $("vav-stop").disabled = s.stopping;
    vavTimer = setTimeout(pollVav, 1000);
    refreshOverrides();
  }
  if (vavHere()) {
    $("vav-error").hidden = !s.error;
    $("vav-error").textContent = s.error ? `No more boxes were started: ${s.error}` : "";
    for (const [name, cell] of Object.entries(vavCells)) {
      const b = s.boxes[name];
      cell.textContent = s.running && b && !b.done ? `${b.phase}${b.left !== null ? `, up to ${timeLeft(b.left)}` : ""}` : "";
    }
    renderVavCount();
    if (s.finished !== was.finished || was.running !== s.running) refresh().then(() => { if (vavHere()) showVavPhases(); }).catch(e => toast(e.message, "err"));
  }
  if (was.running && !s.running) {
    const stuck = Object.values(s.boxes).some(b => b.stuck);
    toast(stuck ? "A box could not be released. Use Release all" : s.error ? "VAV tests ended early" : `VAV tests ended, ${s.finished} of ${s.total} boxes finished`, stuck || s.error ? "err" : "ok");
    refreshOverrides();
  }
}
function showVavPhases() {
  for (const [name, cell] of Object.entries(vavCells)) {
    const b = vavRun.boxes[name];
    if (vavRun.running && b && !b.done) cell.textContent = b.phase;
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollVav(); });
