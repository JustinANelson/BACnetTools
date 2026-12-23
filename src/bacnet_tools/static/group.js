"use strict";
// Group control: command dampers and heating valves on many boxes, and watch them all. Loaded after balance.js.

let hold = { items: [], problems: [] };
let holdTimer = 0;
let watchTimer = 0;
let watching = 0; // changes when the table is rebuilt for another job, so late replies are ignored
let boxOff = new Set(); // boxes the tech has unticked
let readings = {}; // box name -> last reply
let boxCells = {}; // box name -> its cells on screen
const READ_AT_ONCE = 8;
const WATCH_MS = 4000;
const genericName = p => p.name.replace(p.controller, "{controller}");

function resetGroup() {
  watching++;
  clearTimeout(watchTimer);
  boxOff = new Set();
  readings = {};
  $("group-point").replaceChildren();
}

const linkedBoxes = () => job.boxes.rows.filter(b => job.controllers.find(c => c.name === b.name)?.binding);
function shownBoxes() {
  const q = $("group-search").value.trim().toLowerCase();
  return linkedBoxes().filter(b => !q || b.name.toLowerCase().includes(q));
}
const chosenBoxes = () => shownBoxes().filter(b => !boxOff.has(b.name));
const roles = () => Object.keys(job.boxes.titles).filter(r => job.boxes.columns[r]);

function renderGroup() {
  renderGroupPoints();
  renderBoxTable();
  watch();
}

// --- Command bar ---
function renderGroupPoints() {
  const was = $("group-point").value;
  const { columns, titles, commands } = job.boxes;
  const main = commands.filter(r => columns[r]);
  const others = pointNames(p => job.command_types.includes(p.obj_type)).filter(([n]) => !main.some(r => columns[r] === n));
  $("group-point").replaceChildren(
    ...main.map(r => el("option", { value: columns[r] }, titles[r])),
    ...(others.length ? [el("optgroup", { label: "Other points" }, ...others.map(([n, count]) => el("option", { value: n }, `${n} (${count})`)))] : []));
  if ([...$("group-point").options].some(o => o.value === was)) $("group-point").value = was;
  renderQuick();
}
const groupPoint = name => job.points.filter(p => p.controller === name && p.address && genericName(p) === $("group-point").value)[0];
function renderQuick() {
  const sample = job.points.find(p => p.address && genericName(p) === $("group-point").value);
  const set = (label, v) => button(label, () => { $("group-value").value = v; });
  const binary = sample && ["BO", "BV"].includes(sample.obj_type);
  $("group-quick").replaceChildren(...(!sample ? [] : binary ? [set("Off (0)", 0), set("On (1)", 1)] : sample.units === "%" ? [0, 50, 100].map(v => set(`${v}%`, v)) : []));
  renderChosen();
}
$("group-point").onchange = renderQuick;

function renderChosen() {
  const chosen = chosenBoxes(), fits = chosen.filter(b => groupPoint(b.name));
  const flows = chosen.map(b => readings[b.name]?.values?.flow?.value).filter(v => typeof v === "number");
  const units = job.points.find(p => genericName(p) === job.boxes.columns.flow)?.units || "";
  $("group-count").textContent = `${chosen.length} of ${linkedBoxes().length} boxes selected` + (flows.length ? `, total airflow ${Math.round(flows.reduce((a, b) => a + b, 0) * 100) / 100} ${units}` : "");
  $("group-go").textContent = `Command ${fits.length}`;
  $("group-go").disabled = !fits.length || hold.stopping;
  const held = heldHere().filter(i => i.point === $("group-point").value && chosen.some(b => b.name === i.controller));
  $("group-release").textContent = held.length ? `Release ${held.length}` : "Release";
  $("group-release").disabled = !held.length || hold.stopping;
}
const heldHere = () => job && hold.job === job.job ? hold.items : [];

$("group-form").onsubmit = ev => {
  ev.preventDefault();
  busy($("group-go"), async () => {
    const controllers = chosenBoxes().filter(b => groupPoint(b.name)).map(b => b.name);
    const point = $("group-point").value, value = $("group-value").value, minutes = $("group-minutes").value;
    const label = $("group-point").selectedOptions[0].textContent;
    if (value === "") { $("group-value").focus(); throw new Error("Enter a value to send"); }
    if (!controllers.length) throw new Error("Select at least one box with this point");
    if (!confirm(`Command ${label} to ${value} on ${controllers.length} box(es) for ${minutes} minutes?\n\nMake sure the fan and pump can take it. Closing every damper can damage ductwork, and closing every valve can leave a pump with no flow.`)) return;
    showHold(await jobPost("group/start", { point, value, minutes, controllers }));
  }).then(() => { if (job) renderChosen(); });
};
$("group-release").onclick = ev => busy(ev.target, async () => {
  showHold(await jobPost("group/release", { point: $("group-point").value, controllers: chosenBoxes().map(b => b.name) }));
}).then(() => { if (job) renderChosen(); });
$("group-stop").onclick = ev => busy(ev.target, async () => { showHold(await post("/api/job/group/stop", {})); });

// --- Live table ---
function renderBoxTable() {
  const cols = roles(), shown = shownBoxes();
  $("group-head").replaceChildren(el("tr", {},
    el("th", {}, el("input", { type: "checkbox", id: "group-all", ariaLabel: "Select all boxes shown", onchange: ev => {
      for (const b of shownBoxes()) if (ev.target.checked) boxOff.delete(b.name); else boxOff.add(b.name);
      renderBoxTable();
    } })), el("th", {}, "Box"), ...cols.map(r => el("th", {}, job.boxes.titles[r]))));
  $("group-all").checked = shown.length > 0 && shown.every(b => !boxOff.has(b.name));
  boxCells = {};
  $("group-rows").replaceChildren(...shown.map(b => {
    const cells = boxCells[b.name] = { note: el("div", { cls: "muted" }) };
    const row = el("tr", {},
      el("td", {}, el("input", { type: "checkbox", checked: !boxOff.has(b.name), ariaLabel: `Select ${b.name}`, onchange: ev => {
        if (ev.target.checked) boxOff.delete(b.name); else boxOff.add(b.name);
        $("group-all").checked = shownBoxes().every(x => !boxOff.has(x.name));
        renderChosen();
      } })), el("td", {}, el("b", {}, b.name), cells.note), ...cols.map(r => cells[r] = el("td")));
    return row;
  }));
  if (!shown.length) {
    const text = !job.boxes.rows.length ? "No boxes have these points. Use Choose points to pick them." : !linkedBoxes().length ? "Find the controllers on the network first, under Controllers." : "Nothing to show.";
    $("group-rows").append(el("tr", {}, el("td", { colSpan: cols.length + 2, cls: "muted" }, text)));
  }
  for (const b of shown) fillBox(b);
  renderChosen();
}
function fillBox(b) {
  const cells = boxCells[b.name];
  if (!cells) return;
  const got = readings[b.name];
  cells.note.textContent = got?.error || "";
  for (const r of roles()) {
    const point = b.points[r], v = got?.values?.[r];
    const held = point && heldHere().find(i => i.id === point.id);
    cells[r].className = held ? "held" : "";
    cells[r].replaceChildren(...[
      el("span", { cls: "box-val" }, !point ? "\u2013" : got?.error ? "?" : v ? `${v.value ?? "no reading"}${v.value !== null && point.units ? ` ${point.units}` : ""}` : "..."),
      v?.fault ? el("span", { cls: "pill critical" }, "fault") : null,
      held ? el("div", { cls: "muted" }, `held at ${held.value}, ${timeLeft(held.left)}`) : null,
    ].filter(Boolean));
  }
}
$("group-search").oninput = renderBoxTable;

async function watch() {
  clearTimeout(watchTimer);
  const mine = ++watching, slug = job?.job, began = Date.now();
  const active = () => mine === watching && job?.job === slug;
  if (!job) return;
  if (!$("tab-group").hidden && !document.hidden) {
    const list = shownBoxes();
    for (let n = 0; n < list.length && active() && !$("tab-group").hidden; n += READ_AT_ONCE) {
      const some = list.slice(n, n + READ_AT_ONCE);
      try {
        const r = await post("/api/job/group/read", { job: slug, controllers: some.map(b => b.name) });
        if (!active()) return;
        Object.assign(readings, r.boxes);
        $("group-time").textContent = `Updated ${new Date().toLocaleTimeString()}`;
      } catch (e) {
        if (!active()) return;
        for (const b of some) readings[b.name] = { error: e.message };
      }
      for (const b of some) fillBox(b);
      renderChosen();
    }
  }
  if (active()) watchTimer = setTimeout(watch, Math.max(500, WATCH_MS - (Date.now() - began)));
}
document.querySelector("[data-tab=group]").addEventListener("click", watch);

$("group-columns").onclick = () => {
  const { titles, columns, commands } = job.boxes;
  const picks = Object.fromEntries(Object.entries(titles).map(([r, title]) => {
    const names = pointNames(p => commands.includes(r) ? job.command_types.includes(p.obj_type) : ["AI", "AO", "AV"].includes(p.obj_type)).map(([n]) => n);
    const sel = el("select", {}, el("option", { value: "" }, "(none)"), ...[...new Set([columns[r], ...names].filter(Boolean))].map(n => el("option", { value: n }, n)));
    sel.value = columns[r];
    return [r, [title, sel]];
  }));
  openDialog("Points on each box", [
    el("p", { cls: "muted flat" }, "Choose the point for each column. Boxes without a point show a dash."),
    el("div", { cls: "form-grid" }, ...Object.values(picks).map(([title, sel]) => field(title, sel))),
  ], [button("Save", ev => busy(ev.target, async () => {
    await jobPost("group/columns", { columns: Object.fromEntries(Object.entries(picks).map(([r, [, sel]]) => [r, sel.value])) });
    $("dlg").close();
    readings = {};
    await refresh();
  }), "btn-primary")]);
};

// --- What is held ---
const timeLeft = s => s > 90 ? `${Math.ceil(s / 60)} min left` : `${s} s left`;
async function pollHold() {
  clearTimeout(holdTimer);
  try { showHold(await getJson("/api/job/group/status")); }
  catch { holdTimer = setTimeout(pollHold, 3000); }
}
function showHold(s) {
  clearTimeout(holdTimer);
  const was = hold;
  hold = s;
  $("group-bar").hidden = !s.running;
  if (s.running) {
    const soonest = Math.min(...s.items.map(i => i.left));
    $("group-text").textContent = s.stopping ? "Releasing group commands..."
      : s.busy ? `${s.busy.what === "release" ? "Releasing" : "Commanding"} ${s.busy.point}: ${s.busy.done} of ${s.busy.total}`
        : s.items.length ? `Group commands hold ${s.items.length} point${s.items.length === 1 ? "" : "s"}, first release: ${timeLeft(soonest)}` : "Starting...";
    $("group-stop").disabled = s.stopping;
    holdTimer = setTimeout(pollHold, 1000);
  }
  const here = job && s.job === job.job;
  $("group-result").hidden = !here || !s.problems.length;
  if (here && s.problems.length) {
    $("group-result").className = `note ${s.problems.some(p => p.stuck) ? "bad" : "warn"}`;
    $("group-result").replaceChildren(el("ul", {}, ...s.problems.map(p => el("li", {}, `${p.controller} ${p.point}: ${p.detail}`))));
  }
  if (was.items.length !== s.items.length || was.running !== s.running) refreshOverrides();
  if (was.running && !s.running) {
    const stuck = s.problems.filter(p => p.stuck).length;
    toast(stuck ? `${stuck} could not be released. Use Release all, or check the controller` : "No group commands are running", stuck ? "err" : "ok");
  }
  if (job && (s.running || was.running)) {
    for (const b of shownBoxes()) fillBox(b);
    renderChosen();
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) { pollHold(); watch(); } });
