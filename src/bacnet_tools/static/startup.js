"use strict";
// Startup checklists, and controllers found on the network. Loaded after closeout.js and uses its helpers.

let units = new Set(); // the units being marked
const MARK_PILL = { pass: "ok", fail: "critical", na: "info", "": "info" };
const markOf = (list, item, unit) => job.marks[`${list.id}:${item.id}:${unit.name}`];
const doneMark = m => m && m.outcome !== "fail";

function resetStartup() {
  units = new Set();
  $("found-card").hidden = true;
  $("found-rows").replaceChildren();
}

function unitProgress(u) {
  const marks = job.checklists.filter(c => u.checklists.includes(c.id)).flatMap(c => c.items.map(i => markOf(c, i, u)));
  return { total: marks.length, done: marks.filter(doneMark).length, fail: marks.filter(m => m?.outcome === "fail").length };
}
function shownUnits() {
  const f = $("unit-filter").value, q = $("unit-search").value.trim().toLowerCase();
  return job.units.filter(u => {
    const p = unitProgress(u);
    return (!q || `${u.name} ${u.type} ${u.location}`.toLowerCase().includes(q)) && (!f || (f === "fail" ? p.fail > 0 : p.done < p.total));
  });
}

function renderStartup() {
  units = new Set(job.units.filter(u => units.has(u.name)).map(u => u.name));
  if (!units.size && job.units.length) units.add(job.units[0].name);
  $("dl-startup").href = jobUrl("startup.csv");
  $("dl-devices").href = jobUrl("devices.csv");
  renderUnits();
  renderChecklists();
  renderDevices();
}

function renderUnits() {
  const shown = shownUnits();
  $("unit-list").replaceChildren(...shown.map(u => {
    const p = unitProgress(u);
    const open = button("", () => { units = new Set([u.name]); renderUnits(); renderChecklists(); });
    open.append(...[
      el("span", { cls: "row-between" }, el("b", {}, u.name), el("span", {}, p.total ? `${p.done}/${p.total}` : "")),
      p.total ? el("progress", { max: p.total, value: p.done, ariaLabel: `${u.name} startup progress` }) : null,
      el("span", { cls: "muted" }, [u.type, u.location, p.fail ? `${p.fail} with a problem` : ""].filter(Boolean).join(", ")),
    ].filter(Boolean));
    return el("div", { cls: `unit-item${units.has(u.name) ? " active" : ""}` },
      el("input", { type: "checkbox", checked: units.has(u.name), ariaLabel: `Select ${u.name}`, onchange: ev => {
        if (ev.target.checked) units.add(u.name); else units.delete(u.name);
        renderUnits();
        renderChecklists();
      } }), open);
  }));
  if (!shown.length) $("unit-list").append(el("p", { cls: "pad muted" }, job.units.length ? "Nothing to show." : "Import a points list or add equipment first."));
}
$("unit-filter").onchange = renderUnits;
$("unit-search").oninput = renderUnits;
$("unit-all").onclick = () => { units = new Set(shownUnits().map(u => u.name)); renderUnits(); renderChecklists(); };

function renderChecklists() {
  const box = $("checklist-card");
  if (!job.checklists.length) {
    box.replaceChildren(el("h2", {}, "Startup checklists"),
      el("p", { cls: "muted flat" }, "Track what is done on each unit before checkout, including the work done in the manufacturer's tool. Start with the example and change it to suit the job."),
      el("div", { cls: "row-gap" }, ...job.checklist_starters.map(s => button(`Use "${s.name}"`, ev => busy(ev.target, async () => {
        await jobPost("startup/checklist/save", { checklist: s });
        await refresh();
      }), "btn-primary big")), button("Write my own", () => editChecklist(null), "big"), button("Copy from another job", copyChecklists, "big")));
    return;
  }
  const chosen = job.units.filter(u => units.has(u.name));
  const lists = job.checklists.map(c => [c, chosen.filter(u => u.checklists.includes(c.id))]).filter(([, fits]) => fits.length);
  const one = chosen.length === 1 ? chosen[0] : null;
  box.replaceChildren(...[
    el("div", { cls: "row-between" }, el("h2", { cls: "point-name" }, one ? one.name : `${chosen.length} units selected`),
      one && el("div", { cls: "row-gap" }, button("Edit", () => editUnit(one)))),
    one ? el("p", { cls: "muted flat" }, [one.type, one.location].filter(Boolean).join(", ") || "No type or location set.")
      : el("p", { cls: "muted flat" }, chosen.length ? "Done and N/A are saved for the selected units that are not marked yet. Units with a problem stay as they are." : "Select units on the left."),
    ...lists.map(([c, fits]) => el("section", { cls: "stack-gap" },
      el("div", { cls: "row-between" }, el("h3", {}, c.name), button("Edit checklist", () => editChecklist(c))),
      el("ol", { cls: "mark-list" }, ...c.items.map(i => itemRow(c, i, fits))))),
    chosen.length && !lists.length ? el("p", { cls: "note" }, "No checklist applies to this type of equipment.") : null,
    el("div", { cls: "row-gap" }, button("New checklist", () => editChecklist(null)), button("Copy from another job", copyChecklists)),
  ].filter(Boolean));
}

function itemRow(c, i, fits) {
  const marks = fits.map(u => markOf(c, i, u));
  const single = fits.length === 1 ? marks[0] : null;
  const state = fits.length === 1
    ? el("span", { cls: `pill ${MARK_PILL[single?.outcome ?? ""]}` }, job.mark_words[single?.outcome ?? ""])
    : el("span", { cls: `pill ${marks.some(m => m?.outcome === "fail") ? "critical" : marks.every(doneMark) ? "ok" : "info"}` }, `${marks.filter(doneMark).length} of ${fits.length}`);
  // For a group, Done and N/A only fill in what is blank, so an open problem is never closed by accident
  const fill = fits.length > 1;
  const mark = async (outcome, note = "") => {
    const initials = needInitials();
    const chosen = fits.filter((_u, n) => fill && ["pass", "na"].includes(outcome) ? !marks[n] : true).map(u => u.name);
    if (!chosen.length) throw new Error("Every selected unit is already marked. Open one to change it");
    await jobPost("startup/mark", { checklist: c.id, item: i.id, outcome, note, initials, units: chosen });
    await refresh();
  };
  return el("li", {},
    el("div", { cls: "grow" }, el("div", { cls: "row-gap" }, el("span", {}, i.text), state),
      single && el("div", { cls: "muted" }, `${single.initials}, ${when(single.ts)}${single.note ? ` - ${single.note}` : ""}`)),
    el("div", { cls: "row-gap" },
      el("button", { type: "button", cls: "btn-ok", disabled: fill ? marks.every(Boolean) : single?.outcome === "pass", onclick: ev => busy(ev.target, () => mark("pass")) }, "Done"),
      button("More", () => noteDialog(c, i, fits, marks, mark))));
}

function noteDialog(c, i, fits, marks, mark) {
  const note = el("textarea", { rows: 3, maxLength: 1000 });
  const save = (label, outcome, cls = "") => button(label, ev => busy(ev.target, async () => {
    if (outcome === "fail" && !note.value.trim()) { note.focus(); throw new Error("Add a note saying what the problem is"); }
    if (!$("initials").value.trim()) $("dlg").close();
    await mark(outcome, note.value.trim());
    $("dlg").close();
  }), cls);
  openDialog(i.text, [
    el("p", { cls: "muted flat" }, fits.length === 1 ? fits[0].name : `For ${fits.length} units`),
    field("Note, such as the tool version or where the backup is", note),
    el("p", { cls: "muted flat" }, "A problem is also added to the issues list."),
  ], [marks.some(Boolean) && save("Clear", ""), save("N/A", "na"), save("Problem", "fail", "btn-danger"), save("Done", "pass", "btn-primary")].filter(Boolean));
}

// --- Editing checklists and equipment ---
function editChecklist(c) {
  const d = structuredClone(c ?? { name: "", types: [], items: [{ id: null, text: "" }] });
  const name = text(d.name, { maxLength: 80 });
  const types = text(d.types.join(", "), { placeholder: "All equipment" });
  const list = el("ol", { cls: "step-edit" });
  const draw = () => {
    const move = (n, by) => { const [x] = d.items.splice(n, 1); d.items.splice(n + by, 0, x); draw(); };
    const small = (label, title, onclick, disabled = false) => el("button", { type: "button", cls: "btn-icon", title, ariaLabel: title, onclick, disabled }, label);
    list.replaceChildren(...d.items.map((x, n) => el("li", {},
      text(x.text, { cls: "grow", maxLength: 200, ariaLabel: `Item ${n + 1}`, oninput: ev => { x.text = ev.target.value; } }),
      el("div", { cls: "step-tools" }, small("\u2191", "Move up", () => move(n, -1), n === 0), small("\u2193", "Move down", () => move(n, 1), n === d.items.length - 1),
        small("\u00d7", "Remove item", () => { d.items.splice(n, 1); draw(); })))));
  };
  draw();
  openDialog(c ? "Edit checklist" : "New checklist", [
    el("div", { cls: "form-grid" }, field("Name", name), field("Only for these equipment types", types)),
    el("div", { cls: "dlg-scroll" }, list),
    el("div", {}, button("Add an item", () => { d.items.push({ id: null, text: "" }); draw(); list.lastChild.querySelector("input").focus(); })),
  ], [c && button("Remove", ev => busy(ev.target, async () => {
    if (!confirm(`Remove the checklist ${c.name}? What was marked leaves the report but stays in the job file.`)) return;
    await jobPost("startup/checklist/remove", { id: c.id });
    $("dlg").close();
    await refresh();
  })), button("Save", ev => busy(ev.target, async () => {
    await jobPost("startup/checklist/save", { id: c?.id ?? null, checklist: { name: name.value, types: types.value, items: d.items } });
    $("dlg").close();
    await refresh();
    toast("Saved", "ok");
  }), "btn-primary")].filter(Boolean));
}

const copyChecklists = ev => busy(ev.target, async () => {
  const jobs = (await getJson("/api/jobs")).jobs.filter(j => j.job.toLowerCase() !== job.job.toLowerCase() && !j.error);
  if (!jobs.length) throw new Error("There is no other job to copy from");
  const pick = el("select", {}, ...jobs.map(j => el("option", { value: j.job }, j.name)));
  openDialog("Copy checklists from another job", [field("Job", pick)], [button("Copy", e2 => busy(e2.target, async () => {
    const r = await jobPost("startup/checklist/copy", { source: pick.value });
    $("dlg").close();
    await refresh();
    toast(`${r.copied.length} checklist(s) copied${r.skipped.length ? `, ${r.skipped.length} already here` : ""}`, r.copied.length ? "ok" : "warn");
  }), "btn-primary")]);
});

$("add-units").onclick = () => {
  const area = el("textarea", { rows: 8, placeholder: "AHU-1, Air handler, Roof\nEF-2, Exhaust fan, Roof" });
  openDialog("Add equipment", [
    field("One per line: name, type, location", area),
    el("p", { cls: "muted flat" }, "Use this for equipment with no points in the list, or to set the type and location of controllers that are."),
  ], [button("Save", ev => busy(ev.target, async () => {
    const r = await jobPost("startup/equipment", { text: area.value });
    $("dlg").close();
    await refresh();
    toast(`${r.count} saved`, "ok");
  }), "btn-primary")]);
};
function editUnit(u) {
  const type = text(u.type, { maxLength: 100 }), location = text(u.location, { maxLength: 100 });
  openDialog(u.name, [el("div", { cls: "form-grid" }, field("Type, such as VAV", type), field("Location", location))], [
    !u.listed && button("Remove", ev => busy(ev.target, async () => {
      if (!confirm(`Remove ${u.name}? What was marked stays in the job file.`)) return;
      await jobPost("startup/equipment/remove", { name: u.name });
      $("dlg").close();
      await refresh();
    })),
    button("Save", ev => busy(ev.target, async () => {
      await jobPost("startup/equipment", { unit: { name: u.name, type: type.value, location: location.value } });
      $("dlg").close();
      await refresh();
    }), "btn-primary")].filter(Boolean));
}

// --- Controllers: what they say about themselves ---
function deviceCells(c) {
  const d = job.units.find(u => u.name === c.name)?.device;
  if (!d) return [el("td", { cls: "muted", colSpan: 2 }, "Not checked yet")];
  return [
    el("td", {}, [d.vendor, d.model].filter(Boolean).join(" "), el("div", { cls: "muted" }, [d.firmware && `firmware ${d.firmware}`, d.application && `application ${d.application}`].filter(Boolean).join(", "))),
    el("td", {}, el("span", { cls: `pill ${!d.online ? "critical" : d.status === "operational" || !d.status ? "ok" : "warn"}` }, d.online ? d.status || "online" : "did not answer"),
      el("div", { cls: "muted" }, when(d.ts))),
  ];
}
function renderDevices() {
  $("device-notes").hidden = !job.device_notes.length;
  $("device-notes").replaceChildren(el("ul", {}, ...job.device_notes.map(n => el("li", {}, n))));
  $("check-devices").disabled = !job.controllers.some(c => c.binding);
}
$("check-devices").onclick = ev => busy(ev.target, async () => {
  const slug = job.job, linked = job.controllers.filter(c => c.binding);
  try {
    for (const [n, c] of linked.entries()) {
      if (job?.job !== slug) return;
      $("check-status").textContent = `Checking ${c.name}, ${n + 1} of ${linked.length}`;
      await post("/api/job/controllers/check", { job: slug, controller: c.name });
    }
  } finally {
    $("check-status").textContent = "";
    if (job?.job === slug) await refresh();
  }
});

// --- Controllers: found on the network but not in the list ---
function renderFound() {
  const have = new Set(job.controllers.flatMap(c => [c.device_instance, c.binding?.device_instance]));
  const extra = devices.filter(d => !have.has(d.instance));
  const twice = d => devices.filter(x => x.instance === d.instance).length > 1;
  $("found-card").hidden = !extra.length;
  $("found-all").disabled = !extra.some(d => !twice(d));
  $("found-rows").replaceChildren(...extra.map(d => el("tr", {},
    el("td", {}, String(d.instance)), el("td", {}, where(d)), el("td", {}, d.vendor),
    el("td", { cls: "actions-cell" }, twice(d) ? el("span", { cls: "pill warn" }, "instance used twice")
      : button("Add to list", ev => busy(ev.target, async () => { await addFound([d]); }))))));
}
async function addFound(list) {
  const slug = job.job;
  let added = 0, points = 0;
  const failed = [];
  try {
    for (const [n, d] of list.entries()) {
      if (job?.job !== slug) return;
      $("found-status").textContent = `Reading device ${d.instance}, ${n + 1} of ${list.length}`;
      try {
        const r = await withConfirm("controllers/add", { ip: d.ip, port: d.port, instance: d.instance, snet: d.snet, sadr: d.sadr, io_only: $("found-io").checked });
        if (r) { added++; points += r.points; }
      } catch (e) { failed.push(`${d.instance}: ${e.message}`); }
    }
  } finally {
    $("found-status").textContent = "";
    if (job?.job === slug) { await refresh(); renderFound(); }
  }
  if (failed.length) toast(`Not added: ${failed.join("; ")}`, "err");
  else if (added) toast(`Added ${points} points from ${added} controller(s)`, "ok");
}
$("found-all").onclick = ev => busy(ev.target, () => {
  const count = i => devices.filter(d => d.instance === i).length;
  const have = new Set(job.controllers.flatMap(c => [c.device_instance, c.binding?.device_instance]));
  return addFound(devices.filter(d => !have.has(d.instance) && count(d.instance) === 1));
});
