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
const roles = () => Object.keys(job.boxes.titles).filter(r => job.boxes.rows.some(b => b.points[r]));

function renderGroup() {
  renderGroupPoints();
  renderBoxTable();
  watch();
}

// --- Command bar ---
function renderGroupPoints() {
  const was = $("group-point").value;
  const { rows, titles, commands } = job.boxes;
  const main = commands.filter(r => rows.some(b => b.points[r]));
  const taken = new Set(rows.flatMap(b => main.map(r => b.points[r]?.id)));
  const others = pointNames(p => job.command_types.includes(p.obj_type) && !taken.has(p.id));
  $("group-point").replaceChildren(
    ...main.map(r => el("option", { value: `role:${r}` }, titles[r])),
    ...(others.length ? [el("optgroup", { label: "Other points" }, ...others.map(([n, count]) => el("option", { value: n }, `${n} (${count})`)))] : []));
  if ([...$("group-point").options].some(o => o.value === was)) $("group-point").value = was;
  renderQuick();
}
// A tag finds each box's own point, whatever its vendor calls it
const groupRole = () => $("group-point").value.startsWith("role:") ? $("group-point").value.slice(5) : "";
const groupLabel = () => job.boxes.titles[groupRole()] ?? $("group-point").value;
function groupPoint(name) {
  const role = groupRole();
  if (!role) return job.points.find(p => p.controller === name && p.address && genericName(p) === $("group-point").value);
  const id = job.boxes.rows.find(b => b.name === name)?.points[role]?.id;
  return id && job.points.find(p => p.id === id);
}
function renderQuick() {
  const sample = job.controllers.map(c => groupPoint(c.name)).find(Boolean);
  const set = (label, v) => button(label, () => { $("group-value").value = v; });
  const binary = sample && ["BO", "BV"].includes(sample.obj_type);
  $("group-quick").replaceChildren(...(!sample ? [] : binary ? [set("Off (0)", 0), set("On (1)", 1)] : sample.units === "%" ? [0, 50, 100].map(v => set(`${v}%`, v)) : []));
  renderChosen();
}
$("group-point").onchange = renderQuick;

function renderChosen() {
  const chosen = chosenBoxes(), fits = chosen.filter(b => groupPoint(b.name));
  const flows = chosen.map(b => readings[b.name]?.values?.flow?.value).filter(v => typeof v === "number");
  const units = job.boxes.rows.find(b => b.points.flow)?.points.flow.units || "";
  $("group-count").textContent = `${chosen.length} of ${linkedBoxes().length} boxes selected` + (flows.length ? `, total airflow ${Math.round(flows.reduce((a, b) => a + b, 0) * 100) / 100} ${units}` : "");
  $("group-go").textContent = `Command ${fits.length}`;
  $("group-go").disabled = !fits.length || hold.stopping;
  const held = heldHere().filter(i => i.point === groupLabel() && chosen.some(b => b.name === i.controller));
  $("group-release").textContent = held.length ? `Release ${held.length}` : "Release";
  $("group-release").disabled = !held.length || hold.stopping;
}
const heldHere = () => job && hold.job === job.job ? hold.items : [];

const groupHold = holdPicker("group", 60);
$("group-hold").replaceChildren(groupHold.row);
$("group-form").onsubmit = ev => {
  ev.preventDefault();
  busy($("group-go"), async () => {
    const controllers = chosenBoxes().filter(b => groupPoint(b.name)).map(b => b.name);
    const point = $("group-point").value, value = $("group-value").value, minutes = groupHold.minutes();
    const label = $("group-point").selectedOptions[0].textContent;
    if (value === "") { $("group-value").focus(); throw new Error("Enter a value to send"); }
    if (!controllers.length) throw new Error("Select at least one box with this point");
    if (!confirm(`Command ${label} to ${value} on ${controllers.length} box(es) for ${minuteWords(minutes)}?\n\nMake sure the fan and pump can take it. Closing every damper can damage ductwork, and closing every valve can leave a pump with no flow.`)) return;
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
    const text = !job.boxes.rows.length ? "No boxes have these points. Use Match points to pick them." : !linkedBoxes().length ? "Find the controllers on the network first, under Controllers." : "Nothing to show.";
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

// --- Matching vendor point names to the generic points ---
$("group-tags").onclick = () => editTags();
function editTags() {
  const { names, tags, rows } = job.boxes;
  const picked = new Map(); // name -> new match, only where the tech or the LLM changed it
  const fromLlm = new Set();
  const now = n => picked.has(n.name) ? picked.get(n.name) : n.by_hand ? n.role : null;
  const search = el("input", { type: "text", placeholder: "Search names", ariaLabel: "Search point names", oninput: () => draw() });
  const body = el("tbody"), more = el("p", { cls: "muted flat" });
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    const shown = names.filter(n => !q || `${n.name} ${n.description} ${n.example}`.toLowerCase().includes(q));
    shown.sort((a, b) => fromLlm.has(b.name) - fromLlm.has(a.name)); // what has to be checked comes first
    body.replaceChildren(...shown.slice(0, 150).map(n => {
      const sel = el("select", { ariaLabel: `Generic point for ${n.name}`, onchange: () => { picked.set(n.name, sel.value === "auto" ? null : sel.value); fromLlm.delete(n.name); mark.hidden = true; } },
        el("option", { value: "auto" }, n.suggested ? `Suggested: ${tags[n.suggested][0]}` : "No suggestion"), el("option", { value: "" }, "Not used"),
        ...Object.entries(tags).map(([r, [title, words]]) => el("option", { value: r }, `${title} (${words})`)));
      sel.value = now(n) ?? "auto";
      const mark = el("div", { cls: "muted", hidden: !fromLlm.has(n.name) }, "From the LLM, check it");
      const spare = n.role && n.used < n.count ? `, but ${n.count - n.used} use another point for this` : "";
      return el("tr", {}, el("td", {}, el("b", {}, n.name), el("div", { cls: "muted" }, [n.types.join(", "), n.units, n.description].filter(Boolean).join(", "))),
        el("td", {}, `${n.count}`, el("div", { cls: "muted" }, `such as ${n.example}${spare}`)), el("td", {}, sel, mark));
    }));
    more.textContent = shown.length > 150 ? `Showing 150 of ${shown.length} names. Search to find the others.` : "";
  };
  draw();
  const vavs = rows.filter(b => b.points.damper || b.points.flow);
  const gaps = ["damper", "flow", "flow_sp", "discharge"].map(r => [r, vavs.filter(b => !b.points[r]).map(b => b.name)]).filter(([, l]) => l.length)
    .map(([r, l]) => el("li", {}, `${tags[r][0]}: missing on ${l.length} of ${vavs.length} boxes, such as ${l.slice(0, 3).join(", ")}`));
  const none = job.controllers.map(c => c.name).filter(n => !rows.some(b => b.name === n));
  if (none.length) gaps.unshift(el("li", {}, `${none.length} of ${job.controllers.length} controllers have no matches yet, such as ${none.slice(0, 3).join(", ")}`));
  openDialog("Match points", [
    el("p", { cls: "muted flat" }, "Match each vendor's point names to your generic points. Match a name once and every controller with that name follows. Check the suggestions before you command anything."),
    gaps.length ? el("ul", { cls: "note warn" }, ...gaps) : null,
    llmPass(matches => {
      for (const [name, role] of Object.entries(matches)) { picked.set(name, role); fromLlm.add(name); }
      search.value = "";
      draw();
    }),
    search,
    el("div", { cls: "scroll tag-scroll" }, el("table", { cls: "match-table" }, el("thead", {}, el("tr", {}, ...["Point name", "Controllers", "Generic point"].map(x => el("th", {}, x)))), body)), more,
  ].filter(Boolean), [button("Edit generic points", () => {
    if (picked.size && !confirm("Leave without saving these matches?")) return;
    $("dlg").close();
    editGeneric();
  }), button("Save", ev => busy(ev.target, async () => {
    if (picked.size) await jobPost("tags", { tags: Object.fromEntries(picked) });
    $("dlg").close();
    readings = {};
    boxView = null;
    await refresh();
  }), "btn-primary")]);
}

// The tech carries the text to an LLM and back, so this works with any of them and sends nothing itself
function llmPass(use) {
  const ask = el("textarea", { rows: 5, readOnly: true, ariaLabel: "Text for the LLM" });
  const reply = el("textarea", { rows: 4, placeholder: "Paste the LLM's whole reply here", ariaLabel: "The LLM's reply" });
  const result = el("div");
  const box = el("details", { cls: "adv-box llm-pass" }, el("summary", {}, "Get a first pass from an LLM"),
    el("p", { cls: "muted flat" }, "Copy this text into an LLM you are allowed to use, then paste its reply below. The text holds this job's point names and descriptions. This tool does not send it anywhere."),
    ask, el("div", { cls: "row-gap" }, button("Copy text", async () => {
      ask.select();
      try { await navigator.clipboard.writeText(ask.value); toast("Copied", "ok"); } catch { toast("Press Ctrl+C to copy the selected text", "warn"); }
    })), reply,
    el("div", { cls: "row-gap" }, button("Use reply", ev => busy(ev.target, async () => {
      const { matches, left_out } = await jobPost("tags/reply", { text: reply.value });
      const count = Object.keys(matches).length;
      use(matches);
      result.replaceChildren(el("p", { cls: "note" }, `${count} ${count === 1 ? "match" : "matches"} filled in below. Check them, then save.`),
        ...(left_out.length ? [el("ul", { cls: "note warn" }, ...left_out.slice(0, 10).map(x => el("li", {}, x)), left_out.length > 10 ? el("li", {}, `and ${left_out.length - 10} more left out`) : null)] : []));
    }))), result);
  box.ontoggle = () => { if (box.open && !ask.value) busy(ask, async () => { ask.value = (await jobPost("tags/ask", {})).text; }); };
  return box;
}

function editGeneric() {
  const { tags, built_in } = job.boxes;
  const rows = [], body = el("tbody");
  const add = (key, title, words) => {
    const row = { key, title: el("input", { type: "text", value: title, maxLength: 60, ariaLabel: "Name" }), tags: el("input", { type: "text", value: words, maxLength: 100, ariaLabel: "Tags", placeholder: "zone air temp sp" }) };
    const line = el("tr", {}, el("td", {}, row.title), el("td", {}, row.tags),
      el("td", {}, built_in.includes(key) ? el("span", { cls: "muted" }, "Used by the tests") : button("Remove", () => { rows.splice(rows.indexOf(row), 1); line.remove(); })));
    rows.push(row);
    body.append(line);
    return row;
  };
  for (const [key, [title, words]] of Object.entries(tags)) add(key, title, words);
  openDialog("Generic points", [
    el("p", { cls: "muted flat" }, "The list that vendor point names are matched to, with Haystack-style tags. Points you add get their own column in group control, and can be commanded there if their tags include cmd."),
    el("div", { cls: "scroll tag-scroll" }, el("table", {}, el("thead", {}, el("tr", {}, ...["Name", "Tags", ""].map(x => el("th", {}, x)))), body)),
    el("div", {}, button("Add a point", () => add("", "", "").title.focus())),
  ], [button("Save", ev => busy(ev.target, async () => {
    await jobPost("tags/generic", { points: rows.map(r => ({ key: r.key, title: r.title.value, tags: r.tags.value })) });
    $("dlg").close();
    await refresh();
    editTags();
  }), "btn-primary")]);
}

// --- What is held ---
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
