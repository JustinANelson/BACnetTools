"use strict";
// VAV air balancing and group commands. Loaded after startup.js. The sums are done by balance.py.

let box = null; // name of the open box
let boxView = null; // what is on screen for it; replaced when another box opens, so late replies are ignored
let boxTimer = 0;
let hold = {};
let holdTimer = 0;
const genericName = p => p.name.replace(p.controller, "{controller}");
const flowsOf = name => job.flows.filter(f => f.controller === name);

function resetBalance() {
  clearTimeout(boxTimer);
  box = boxView = null;
  $("group-ctrls").replaceChildren();
  $("group-point").replaceChildren();
}

function renderBalance() {
  const names = [...new Set(job.flows.map(f => f.controller))];
  if (!names.includes(box)) box = names[0] ?? null;
  $("dl-balance").href = jobUrl("balance.csv");
  $("box-list").replaceChildren(...names.map(name => {
    const rows = flowsOf(name), done = rows.filter(f => f.status === "pass").length;
    return el("button", { type: "button", cls: `ctrl-item${name === box ? " active" : ""}`, onclick: () => { box = name; boxView = null; renderBalance(); } },
      el("span", { cls: "row-between" }, el("b", {}, name), el("span", {}, `${done}/${rows.length}`)),
      el("progress", { max: rows.length, value: done, ariaLabel: `${name} balancing progress` }),
      el("span", { cls: "muted" }, [rows.some(f => f.status === "fail") && "outside tolerance", rows.some(f => f.status === "retest") && "design changed"].filter(Boolean).join(", ")));
  }));
  if (!names.length) $("box-list").append(el("p", { cls: "pad muted" }, "Add design airflows to list the boxes here."));
  renderBox();
  renderGroupForm();
}

// --- One box ---
function renderBox() {
  const card = $("box-card");
  if (!job.balance_setup.flow || box === null) {
    clearTimeout(boxTimer);
    boxView = null;
    card.replaceChildren(el("h2", {}, "Air balancing"),
      el("ol", { cls: "step-list" },
        el("li", {}, "Choose which points hold the airflow, its setpoint and the flow factor. ", button(job.balance_setup.flow ? "Change points" : "Choose points", editSetup, job.balance_setup.flow ? "" : "btn-primary")),
        el("li", {}, "Enter the design airflows from the schedule. ", button("Enter design airflows", editDesigns, job.balance_setup.flow ? "btn-primary" : "")),
        el("li", {}, "Drive each box to its design airflow, measure it with a hood, and enter what you measured.")));
    return;
  }
  // Keep what is being typed when the job refreshes
  const keep = boxView?.name === box ? { inputs: boxView.inputs, data: boxView.data } : { inputs: {}, data: null };
  const me = boxView = { name: box, live: el("div", { cls: "live-grid" }), notes: el("div"), drive: {}, ...keep };
  const rows = flowsOf(box);
  card.replaceChildren(
    el("div", { cls: "row-between" }, el("h2", { cls: "point-name" }, box), button("Edit design", () => editDesign(box))),
    me.live, me.notes,
    ...rows.map(f => flowCard(me, f)),
    el("div", { cls: "row-gap" }, me.release = button("Release to automatic", ev => busy(ev.target, async () => {
      const p = me.data.points.setpoint;
      if (await withConfirm("point/release", { point: p.point, address: p.address })) toast("Released to automatic control", "ok");
      await refreshOverrides();
      await readBox(me);
    }), "big")));
  showBox(me);
  readBox(me);
}

function flowCard(me, f) {
  const last = f.last;
  const input = me.inputs[f.target] ??= { measured: el("input", { type: "number", min: 0, step: "any", inputMode: "decimal" }), note: text("", { maxLength: 1000 }) };
  const drive = me.drive[f.target] = button(`Drive to ${f.design}`, ev => busy(ev.target, async () => {
    const p = me.data.points.setpoint;
    const r = await withConfirm("point/command", { point: p.point, address: p.address, value: f.design });
    if (r?.warning) toast(r.warning, "warn");
    await refreshOverrides();
    await readBox(me);
  }), "big");
  return el("section", { cls: "flow-card stack-gap" },
    el("div", { cls: "row-between" }, el("h3", {}, `${job.balance_words.targets[f.target]}: ${f.design}`), pill(f.status)),
    el("div", { cls: "flow-entry" }, drive, field("Measured airflow", input.measured), field("Note", input.note),
      button("Record", ev => busy(ev.target, () => recordFlow(me, f, input)), "btn-primary big")),
    last && el("p", { cls: "muted flat" }, `Last: measured ${last.measured}, ${last.percent}% of ${last.design}${last.reading !== null ? `, controller read ${last.reading}` : ""}. ${last.initials}, ${when(last.ts)}${last.note ? ` - ${last.note}` : ""}`),
    last?.detail && f.status === "fail" ? el("p", { cls: "note bad" }, last.detail.charAt(0).toUpperCase() + last.detail.slice(1) + ".") : null,
    last?.new_factor ? el("p", { cls: "note" }, `To make the controller agree with your measurement, change the flow factor from ${last.factor} to ${last.new_factor} in the vendor's tool, then measure again.`) : null);
}

async function recordFlow(me, f, input) {
  const initials = needInitials();
  if (input.measured.value === "") { input.measured.focus(); throw new Error("Enter the airflow you measured"); }
  const flow = me.data?.points.flow;
  if ((!flow || flow.value === null) && !confirm("There is no live airflow reading from the controller. Record your measurement without it?")) return;
  const { result } = await jobPost("balance/record", {
    controller: f.controller, target: f.target, design: f.design, initials, measured: input.measured.value, note: input.note.value,
    reading: flow?.value ?? null, factor: me.data?.points.factor?.value ?? null,
  });
  input.measured.value = input.note.value = "";
  await refresh();
  toast(result.outcome === "pass" ? `Within tolerance, ${result.percent}% of design` : "Outside tolerance, added to issues", result.outcome === "pass" ? "ok" : "warn");
}

async function readBox(me) {
  clearTimeout(boxTimer);
  if (boxView !== me || !job) return;
  if (!$("tab-balance").hidden && !document.hidden) {
    let data = null, problem = "";
    try { data = await jobPost("balance/read", { controller: me.name }); } catch (e) { problem = e.message; }
    if (boxView !== me) return;
    me.data = data; // never record a stale reading
    me.problem = problem;
    showBox(me);
  }
  clearTimeout(boxTimer);
  boxTimer = setTimeout(() => readBox(me), 3000);
}
function showBox(me) {
  const p = me.data?.points ?? {};
  me.live.replaceChildren(...Object.entries(job.balance_words.roles).filter(([role]) => job.balance_setup[role]).map(([role, title]) =>
    el("div", { cls: "hero-val-box" }, el("div", { cls: "card-sub" }, title), el("div", { cls: "live-num" }, p[role] ? `${p[role].value ?? "No reading"} ${p[role].units}` : "..."),
      role === "setpoint" && p[role]?.ours ? el("div", { cls: "muted" }, "overridden by you") : null)));
  const problems = [me.problem, ...(me.data?.problems ?? [])].filter(Boolean);
  me.notes.className = problems.length ? "note warn" : "";
  me.notes.textContent = problems.join("; ");
  for (const b of Object.values(me.drive)) {
    b.disabled = !p.setpoint;
    b.hidden = !job.balance_setup.setpoint;
  }
  me.release.hidden = !job.balance_setup.setpoint;
  me.release.disabled = !p.setpoint?.overridden;
  me.release.classList.toggle("btn-danger", Boolean(p.setpoint?.ours));
}

// --- Setup and design airflows ---
$("balance-setup").onclick = () => editSetup();
$("balance-designs").onclick = () => editDesigns();
function pointNames(filter = () => true) {
  const counts = new Map();
  for (const p of job.points) if (p.address && filter(p)) counts.set(genericName(p), (counts.get(genericName(p)) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}
function editSetup() {
  const s = job.balance_setup;
  const analog = p => ["AI", "AO", "AV"].includes(p.obj_type);
  const choose = (role, filter) => {
    const names = pointNames(filter).map(([n]) => n);
    const sel = el("select", {}, el("option", { value: "" }, "(none)"), ...[...new Set([s[role], ...names].filter(Boolean))].map(n => el("option", { value: n }, n)));
    sel.value = s[role];
    return sel;
  };
  const flow = choose("flow", analog), setpoint = choose("setpoint", p => ["AO", "AV"].includes(p.obj_type)), factor = choose("factor", analog);
  const tolerance = el("input", { type: "number", min: 1, max: 50, value: s.tolerance });
  const formula = el("select", {}, ...Object.entries(job.balance_words.formulas).map(([k, v]) => el("option", { value: k }, v)));
  formula.value = s.formula;
  openDialog("Balancing setup", [
    el("div", { cls: "form-grid" }, field("Airflow reading", flow), field("Airflow setpoint to command (optional)", setpoint),
      field("Flow factor (optional)", factor), field("Tolerance, percent of design", tolerance)),
    field("How the controller uses its flow factor", formula),
    el("p", { cls: "muted flat" }, "Check the controller's manual for the factor. It is only read, never changed."),
  ], [button("Save", ev => busy(ev.target, async () => {
    if (!flow.value) throw new Error("Choose the airflow reading");
    await jobPost("balance/setup", { setup: { flow: flow.value, setpoint: setpoint.value, factor: factor.value, tolerance: tolerance.value, formula: formula.value } });
    $("dlg").close();
    boxView = null;
    await refresh();
  }), "btn-primary")]);
}
function editDesigns() {
  const area = el("textarea", { rows: 9, placeholder: "VAV-1, 800, 200, 400\nVAV-2, 650, 150" });
  area.value = Object.entries(job.designs).filter(([n]) => job.controllers.some(c => c.name === n)).map(([n, d]) => [n, d.max ?? "", d.min ?? "", d.heat ?? ""].join(", ")).join("\n");
  openDialog("Design airflows", [
    field("One box per line: controller, cooling maximum, minimum, heating maximum", area),
    el("p", { cls: "muted flat" }, "You can paste these four columns from Excel. Leave out what a box does not have. If you change a design, that airflow has to be measured again."),
  ], [button("Save", ev => busy(ev.target, async () => {
    const r = await jobPost("balance/designs", { text: area.value });
    $("dlg").close();
    await refresh();
    toast(`${r.count} box(es) saved`, "ok");
  }), "btn-primary")]);
}
function editDesign(name) {
  const inputs = Object.fromEntries(Object.keys(job.balance_words.targets).map(t => [t, el("input", { type: "number", min: 0, step: "any", value: job.designs[name]?.[t] ?? "" })]));
  openDialog(`${name} design airflows`, [el("div", { cls: "form-grid" }, ...Object.entries(inputs).map(([t, i]) => field(job.balance_words.targets[t], i)))], [
    button("Save", ev => busy(ev.target, async () => {
      await jobPost("balance/designs", { controller: name, design: Object.fromEntries(Object.entries(inputs).map(([t, i]) => [t, i.value])) });
      $("dlg").close();
      await refresh();
    }), "btn-primary")]);
}

// --- Group commands ---
function renderGroupForm() {
  const names = pointNames(p => job.command_types.includes(p.obj_type));
  const was = $("group-point").value;
  $("group-point").replaceChildren(...names.map(([n, count]) => el("option", { value: n }, `${n} (${count})`)));
  if (names.some(([n]) => n === was)) $("group-point").value = was;
  renderGroupControllers();
}
function renderGroupControllers() {
  const name = $("group-point").value;
  const off = new Set([...$("group-ctrls").querySelectorAll("input:not(:checked)")].map(b => b.value));
  const fits = job.controllers.filter(c => c.binding && job.points.some(p => p.controller === c.name && p.address && genericName(p) === name));
  $("group-ctrls").replaceChildren(...fits.map(c => el("label", {}, el("input", { type: "checkbox", value: c.name, checked: !off.has(c.name) }), ` ${c.name}`)));
  if (!fits.length) $("group-ctrls").append(el("span", { cls: "muted" }, "Find controllers on the network first."));
  $("group-go").disabled = Boolean(hold.running) || !fits.length;
}
$("group-point").onchange = renderGroupControllers;
const pickGroup = on => { for (const b of $("group-ctrls").querySelectorAll("input")) b.checked = on; };
$("group-all").onclick = () => pickGroup(true);
$("group-none").onclick = () => pickGroup(false);
$("group-form").onsubmit = ev => {
  ev.preventDefault();
  busy($("group-go"), async () => {
    const controllers = [...$("group-ctrls").querySelectorAll("input:checked")].map(b => b.value);
    const point = $("group-point").value, value = $("group-value").value, minutes = $("group-minutes").value;
    if (value === "") { $("group-value").focus(); throw new Error("Enter a value to send"); }
    if (!controllers.length) throw new Error("Choose at least one controller");
    if (!confirm(`Command ${point} to ${value} on ${controllers.length} controller(s) for ${minutes} minutes?\n\nMake sure the equipment can take it. For example, closing every damper while the fan runs can damage ductwork.`)) return;
    showHold(await jobPost("group/start", { point, value, minutes, controllers }));
  }).then(renderGroupControllers);
};
$("group-stop").onclick = ev => busy(ev.target, async () => { showHold(await post("/api/job/group/stop", {})); });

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
    const left = s.left > 90 ? `${Math.ceil(s.left / 60)} min` : `${s.left} s`;
    $("group-text").textContent = s.phase === "releasing" || s.stopping ? `Releasing ${s.point}...`
      : s.phase === "holding" ? `${s.point} held at ${s.value} on ${s.held.length} controller(s), released in ${left}`
        : `Commanding ${s.point}: ${s.held.length + s.skipped.length} of ${s.total}`;
    $("group-stop").disabled = s.stopping || s.phase === "releasing";
    holdTimer = setTimeout(pollHold, 1000);
  }
  const here = job && s.job === job.job;
  $("group-result").hidden = !here || !(s.skipped?.length || s.unreleased?.length);
  if (here) {
    $("group-result").className = `note ${s.unreleased.length ? "bad" : "warn"}`;
    $("group-result").replaceChildren(el("ul", {},
      ...s.unreleased.map(n => el("li", {}, `${n}: could not be released. Use Release all, or check the controller`)),
      ...s.skipped.map(x => el("li", {}, `${x.controller}: ${x.detail}`))));
  }
  if (was.running !== s.running || was.phase !== s.phase) {
    refreshOverrides();
    if (job) renderGroupControllers();
    if (was.running && !s.running) toast(s.unreleased.length ? `${s.unreleased.length} could not be released` : `Group command ended. ${s.held.length} released`, s.unreleased.length ? "err" : "ok");
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollHold(); });
