"use strict";
// Issues, snapshots, trends and the report. Loaded after job.js and uses its helpers.

const when = ts => new Date(ts).toLocaleString();
const field = (label, input) => el("label", { cls: "stack" }, label, input);
const text = (value = "", props = {}) => el("input", { type: "text", value: value ?? "", ...props });
function needInitials() {
  const initials = $("initials").value.trim();
  if (!initials) { $("initials").focus(); throw new Error("Enter your initials at the top first"); }
  return initials;
}
const jobUrl = (path, extra = {}) => `/api/job/${path}?${new URLSearchParams({ job: job.job, ...extra })}`;
const table = (heads, rows) => el("div", { cls: "table-wrapper" }, el("table", {},
  el("thead", {}, el("tr", {}, ...heads.map(h => el("th", {}, h)))), el("tbody", {}, ...rows)));

function renderCloseout() {
  renderIssues();
  renderSnapshots();
  renderTrends();
  renderReport();
}

function resetCloseout() {
  compared = null;
  shownTrend = null;
  reportDirty = false;
  $("compare-out").replaceChildren();
  $("trend-out").replaceChildren();
}

// --- Issues ---
const issueNo = i => i.no || String(i.id); // a shared job uses the initials of whoever raised it
const ISSUE_PILL = { open: "critical", fixed: "warn", closed: "ok" };
function renderIssues() {
  const f = $("issue-filter").value;
  const open = job.issues.filter(i => i.status !== "closed").length;
  $("tab-issues-btn").textContent = open ? `Issues (${open})` : "Issues";
  const rows = job.issues.filter(i => f === "all" || (f === "" ? i.status !== "closed" : i.status === f))
    .sort((a, b) => (a.status === "closed") - (b.status === "closed") || b.id - a.id);
  $("issue-rows").replaceChildren(...rows.map(i => {
    const last = i.log.at(-1);
    return el("tr", {},
      el("td", {}, issueNo(i)), el("td", {}, el("span", { cls: `pill ${ISSUE_PILL[i.status]}` }, job.issue_statuses[i.status])),
      el("td", {}, i.controller), el("td", {}, i.title), el("td", {}, i.assigned),
      el("td", {}, `${last.initials}, ${when(last.ts)}`),
      el("td", { cls: "actions-cell" }, button("Open", () => editIssue(i)), issueSource(i)));
  }));
  if (!rows.length) $("issue-rows").append(el("tr", {}, el("td", { colSpan: 7, cls: "muted" }, job.issues.length ? "Nothing to show." : "No issues yet. A failed point or test adds one by itself.")));
}
$("issue-filter").onchange = renderIssues;

// A button that goes to the point or test an issue came from
function issueSource(i) {
  const [kind, id] = i.key.split(":");
  if (kind === "point") {
    const p = job.points.find(x => x.id === id);
    return p && button("Check point", () => { ctrl = p.controller; showTab("checkout"); render(); openPoint(p); });
  }
  if (kind === "balance") {
    return job.flows.some(f => f.controller === i.controller) && button("Go to balancing", () => { box = i.controller; showTab("balance"); renderBalance(); });
  }
  if (kind === "vav") {
    return vavBoxes().includes(i.controller) && button("Go to VAV test", () => { vavOn = new Set([i.controller]); $("vav-search").value = ""; showTab("vav"); renderVavTable(); });
  }
  if (kind === "startup") {
    return job.units.some(u => u.name === i.controller) && button("Go to startup", () => {
      units = new Set([i.controller]);
      showTab("startup");
      renderStartup();
    });
  }
  if (kind === "test") {
    const t = job.tests.find(x => String(x.id) === id);
    return t && button("Go to test", () => {
      if (draft && !confirm("Leave without saving this test?")) return;
      draft = null;
      testId = t.id;
      picked = new Set([i.controller]);
      showTab("tests");
      renderTests();
    });
  }
  return null;
}

$("new-issue").onclick = () => editIssue({ id: null, title: "", controller: "", assigned: "", status: "open", key: "", log: [] });
function editIssue(i) {
  const title = text(i.title, { maxLength: 200 }), assigned = text(i.assigned, { maxLength: 80, placeholder: "Trade, company or person" });
  const controller = el("select", {}, el("option", { value: "" }, "(whole job)"),
    ...[...new Set([...job.controllers.map(c => c.name), i.controller].filter(Boolean))].map(n => el("option", { value: n }, n)));
  controller.value = i.controller;
  const status = el("select", {}, ...Object.entries(job.issue_statuses).map(([k, v]) => el("option", { value: k }, v)));
  status.value = i.status;
  const note = el("textarea", { rows: 3, maxLength: 1000 });
  openDialog(i.id === null ? "New issue" : `Issue ${issueNo(i)}`, [
    field("What is wrong", title),
    el("div", { cls: "form-grid" }, field("Controller", controller), field("Assigned to", assigned), i.id === null ? null : field("Status", status)),
    field(i.id === null ? "Details (optional)" : "Add a note", note),
    i.log.length ? el("div", { cls: "issue-log" }, ...[...i.log].reverse().map(e => el("div", {},
      el("b", {}, job.issue_statuses[e.status]), el("span", { cls: "muted" }, `  ${e.initials}, ${when(e.ts)}`), e.note ? el("div", {}, e.note) : null))) : null,
  ].filter(Boolean), [button("Save", ev => busy(ev.target, async () => {
    const initials = $("initials").value.trim();
    if (!initials) { $("dlg").close(); needInitials(); }
    await jobPost("issue/save", { id: i.id, initials, issue: {
      title: title.value, controller: controller.value, assigned: assigned.value, status: status.value, note: note.value } });
    $("dlg").close();
    await refresh();
    toast("Saved", "ok");
  }), "btn-primary")]);
}

// --- Snapshots ---
let compared = null; // the pair on screen, so a refresh does not lose it
let allReadings = false;

function renderSnapshots() {
  const chosen = new Set([...$("snap-ctrls").querySelectorAll("input:checked")].map(b => b.value));
  const first = !$("snap-ctrls").children.length;
  const linked = job.controllers.filter(c => c.binding);
  $("snap-ctrls").replaceChildren(...linked.map(c => el("label", {},
    el("input", { type: "checkbox", value: c.name, checked: first || chosen.has(c.name) }), ` ${c.name}`)));
  if (!linked.length) $("snap-ctrls").append(el("span", { cls: "muted" }, "Find controllers on the network first."));
  $("snap-rows").replaceChildren(...[...job.snapshots].reverse().map(s => {
    const bad = s.controllers.filter(c => c.error || !c.complete);
    return el("tr", {},
      el("td", {}, el("b", {}, s.label)), el("td", {}, `${s.initials}, ${when(s.ts)}`),
      el("td", {}, `${s.controllers.length - s.controllers.filter(c => c.error).length} of ${s.total} controllers, ${s.controllers.reduce((n, c) => n + c.points, 0)} points`,
        ...bad.slice(0, 5).map(c => el("div", { cls: "muted" }, `${c.name}: ${c.error || "only partly read"}`))),
      el("td", { cls: "actions-cell" }, button("Remove", ev => busy(ev.target, () => removeRecording("snapshot", s.id, s.label)))));
  }));
  if (!job.snapshots.length) $("snap-rows").append(el("tr", {}, el("td", { colSpan: 4, cls: "muted" }, "No snapshots yet.")));
  const old = [$("cmp-before").value, $("cmp-after").value];
  const options = () => job.snapshots.map(s => el("option", { value: s.id }, `${s.label}, ${when(s.ts)}`));
  $("cmp-before").replaceChildren(...options());
  $("cmp-after").replaceChildren(...options());
  $("cmp-before").value = job.snapshots.some(s => String(s.id) === old[0]) ? old[0] : job.snapshots.at(-2)?.id ?? "";
  $("cmp-after").value = job.snapshots.some(s => String(s.id) === old[1]) && job.snapshots.length > 2 ? old[1] : job.snapshots.at(-1)?.id ?? "";
  $("cmp-card").hidden = job.snapshots.length < 2;
}

$("snap-form").onsubmit = ev => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    const initials = needInitials();
    const controllers = [...$("snap-ctrls").querySelectorAll("input:checked")].map(b => b.value);
    await jobPost("snapshot/start", { label: $("snap-label").value, initials, controllers });
    $("snap-label").value = "";
    await pollRecording();
  });
};
$("snap-stop").onclick = ev => busy(ev.target, async () => { await jobPost("snapshot/stop", {}); await pollRecording(); });
const pickSnap = on => { for (const b of $("snap-ctrls").querySelectorAll("input")) b.checked = on; };
$("snap-all").onclick = () => pickSnap(true);
$("snap-none").onclick = () => pickSnap(false);
$("cmp-go").onclick = ev => busy(ev.target, async () => {
  compared = await getJson(jobUrl("snapshot/compare", { before: $("cmp-before").value, after: $("cmp-after").value }));
  renderCompared();
});

const shown = v => v === null || v === undefined || v === "" ? "none" : v === true ? "yes" : v === false ? "no" : String(v);
function renderCompared() {
  const rows = compared.controllers.flatMap(c => [...c.settings, ...(allReadings ? c.readings : [])].map(x => el("tr", {},
    ...[c.controller, x.name || x.object, x.what, shown(x.before), shown(x.after)].map(v => el("td", {}, v)))));
  const problems = compared.controllers.flatMap(c => c.problems.map(p => `${c.controller}: ${p}`));
  const readings = compared.controllers.reduce((n, c) => n + c.readings.length, 0);
  $("compare-out").replaceChildren(...[
    el("h3", {}, `${compared.before.label} to ${compared.after.label}`),
    problems.length ? el("div", { cls: "note warn" }, el("b", {}, "Not fully compared"), el("ul", {}, ...problems.slice(0, 30).map(p => el("li", {}, p)))) : null,
    readings ? el("label", {}, el("input", { type: "checkbox", checked: allReadings, onchange: ev => { allReadings = ev.target.checked; renderCompared(); } }),
      ` Show ${readings} normal change${readings === 1 ? "" : "s"} to inputs and outputs too`) : null,
    rows.length ? table(["Controller", "Point", "What changed", "Before", "After"], rows.slice(0, 1000)) : el("p", { cls: "note ok" }, "No settings, setpoints or overrides changed."),
    rows.length > 1000 ? el("p", { cls: "muted" }, `${rows.length - 1000} more not shown`) : null,
  ].filter(Boolean));
}

async function removeRecording(kind, id, name) {
  if (!confirm(`Delete ${name}? This cannot be undone.`)) return;
  await jobPost("recording/remove", { kind, id });
  if (kind === "trend" && shownTrend === id) { shownTrend = null; $("trend-out").replaceChildren(); }
  if (kind === "snapshot" && compared && [compared.before.id, compared.after.id].includes(id)) { compared = null; $("compare-out").replaceChildren(); }
  await refresh();
}

// --- Trends ---
const trendPick = new Set();
let shownTrend = null;

function renderTrendPoints() {
  const q = $("trend-search").value.trim().toLowerCase();
  const linked = new Set(job.controllers.filter(c => c.binding).map(c => c.name));
  const all = job.points.filter(p => p.address && linked.has(p.controller));
  for (const id of [...trendPick]) if (!all.some(p => p.id === id)) trendPick.delete(id);
  const rows = all.filter(p => trendPick.has(p.id) || !q || `${p.controller} ${p.name} ${p.address}`.toLowerCase().includes(q));
  $("trend-points").replaceChildren(...rows.slice(0, 200).map(p => el("label", {}, el("input", {
    type: "checkbox", checked: trendPick.has(p.id),
    onchange: ev => { if (ev.target.checked) trendPick.add(p.id); else trendPick.delete(p.id); trendCount(); },
  }), ` ${p.controller} ${p.name}`)));
  if (rows.length > 200) $("trend-points").append(el("span", { cls: "muted" }, `${rows.length - 200} more. Search to narrow the list.`));
  if (!all.length) $("trend-points").append(el("span", { cls: "muted" }, "Find controllers on the network first."));
  trendCount();
}
const trendCount = () => { $("trend-count").textContent = `${trendPick.size} of 12 points chosen`; };
$("trend-search").oninput = renderTrendPoints;

function renderTrends() {
  renderTrendPoints();
  const live = recording.trend;
  $("trend-rows").replaceChildren(...[...job.trends].reverse().map(t => {
    const now = live?.running && live.job === job.job && live.id === t.id;
    return el("tr", { cls: t.id === shownTrend ? "active" : "" },
      el("td", {}, el("b", {}, t.name)), el("td", {}, `${t.initials}, ${when(t.started)}`),
      el("td", {}, `${t.points.length} point${t.points.length === 1 ? "" : "s"}, every ${t.every} s`),
      el("td", {}, now ? "Recording" : t.ended ? t.reason.charAt(0).toUpperCase() + t.reason.slice(1) : "Ended when the program closed"),
      el("td", { cls: "actions-cell" }, button("Show", ev => busy(ev.target, () => showTrend(t.id, true))),
        el("a", { cls: "btn", href: jobUrl("trend.csv", { trend: t.id }) }, "CSV"),
        button("Remove", ev => busy(ev.target, () => removeRecording("trend", t.id, t.name)))));
  }));
  if (!job.trends.length) $("trend-rows").append(el("tr", {}, el("td", { colSpan: 5, cls: "muted" }, "No trends yet.")));
}

$("trend-form").onsubmit = ev => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    const initials = needInitials();
    // Keep the order of the points list, so related points stay together
    const points = job.points.filter(p => trendPick.has(p.id)).map(p => p.id);
    const minutes = Number($("trend-for").value) * Number($("trend-unit").value);
    const r = await jobPost("trend/start", { name: $("trend-name").value, points, every: $("trend-every").value, minutes: $("trend-for").value === "" ? "" : minutes, initials });
    $("trend-name").value = "";
    await refresh();
    await pollRecording();
    await showTrend(r.id, true);
  });
};
$("trend-stop").onclick = ev => busy(ev.target, async () => { await jobPost("trend/stop", {}); await pollRecording(); });

async function showTrend(id, scroll = false) {
  const slug = job.job;
  const r = await getJson(jobUrl("trend", { trend: id }));
  if (job?.job !== slug) return;
  shownTrend = id;
  const box = el("div");
  box.innerHTML = r.html; // made and escaped by trend.py
  $("trend-out").replaceChildren(el("div", { cls: "row-between" }, el("h2", {}, r.trend.name),
    el("span", { cls: "muted", id: "trend-read" }, `${r.count} reading${r.count === 1 ? "" : "s"}`)), box);
  followPointer(box, r);
  for (const [i, row] of [...$("trend-rows").children].entries()) row.classList.toggle("active", [...job.trends].reverse()[i]?.id === id);
  if (scroll) $("trend-card").scrollIntoView({ block: "nearest" });
}

// One line across every chart, with each point's value at that moment
function followPointer(box, r) {
  const plots = [...box.querySelectorAll(".trend-plot")];
  if (!plots.length) return;
  const span = Math.max(1, r.samples.at(-1).t), idle = $("trend-read").textContent;
  const marks = plots.map(p => {
    const line = el("i", { cls: "cross", hidden: true }), tip = el("span", { cls: "tip", hidden: true });
    p.append(line, tip);
    return { p, line, tip };
  });
  const hide = () => { for (const m of marks) m.line.hidden = m.tip.hidden = true; $("trend-read").textContent = idle; };
  for (const p of plots) {
    p.onpointermove = ev => {
      const area = p.querySelector("svg").getBoundingClientRect();
      const t = Math.min(1, Math.max(0, (ev.clientX - area.left) / area.width)) * span;
      const s = r.samples.reduce((a, b) => Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a);
      const x = area.left - p.getBoundingClientRect().left + area.width * Math.min(1, s.t / span);
      marks.forEach((m, i) => {
        m.line.hidden = m.tip.hidden = false;
        m.line.style.left = `${x}px`;
        m.tip.textContent = s.v[i] === null ? "no reading" : `${Number(s.v[i].toPrecision(5))} ${r.trend.points[i].units || ""}`;
        const flip = x > p.clientWidth - 110;
        m.tip.style.left = flip ? "auto" : `${x + 8}px`;
        m.tip.style.right = flip ? `${p.clientWidth - x + 8}px` : "auto";
      });
      $("trend-read").textContent = when(s.ts);
    };
    p.onpointerleave = hide;
  }
}

// --- Snapshot and trend progress ---
let recording = {};
let recordTimer = 0;
async function pollRecording() {
  clearTimeout(recordTimer);
  let next;
  try { next = await getJson("/api/job/recording"); }
  catch { recordTimer = setTimeout(pollRecording, 5000); return; }
  const was = recording;
  recording = next;
  const { snapshot: s, trend: t } = next;
  const elsewhere = x => job && x.job !== job.job ? " (in another job)" : "";
  $("snap-now").hidden = !s.running;
  if (s.running) $("snap-text").textContent = `Reading ${s.controller}, ${s.done} of ${s.total} done${elsewhere(s)}`;
  $("trend-now").hidden = !t.running;
  if (t.running) $("trend-text").textContent = `Recording ${t.name}: ${t.count} reading${t.count === 1 ? "" : "s"}${elsewhere(t)}${t.missed ? `. ${t.missed}` : ""}`;
  $("snap-go").disabled = s.running;
  $("trend-go").disabled = t.running;
  if (job && (was.trend?.running !== t.running || was.trend?.id !== t.id)) renderTrends(); // its state just changed
  for (const [kind, x] of [["snapshot", s], ["trend", t]]) {
    if (!was[kind]?.running || x.running) continue;
    toast(x.error || (kind === "snapshot" ? (x.done < x.total ? "Snapshot stopped early" : "Snapshot taken") : "Trend finished"), x.error ? "err" : "ok");
    if (job) await refresh().catch(e => toast(e.message, "err"));
  }
  if (shownTrend !== null && t.id === shownTrend && job?.job === t.job && t.count !== was.trend?.count
      && !$("tab-trends").hidden && !$("trend-out").matches(":hover")) await showTrend(shownTrend).catch(() => {});
  if (s.running || t.running) recordTimer = setTimeout(pollRecording, 1500);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollRecording(); });

// --- Report ---
let reportDirty = false; // unsaved typing is never replaced by a refresh
function renderReport() {
  const s = job.summary;
  $("report-state").replaceChildren(s.outstanding.length
    ? el("div", { cls: "note warn" }, el("b", {}, "Still outstanding"), el("ul", {}, ...s.outstanding.map(x => el("li", {}, x))))
    : el("p", { cls: "note ok" }, s.points || s.startup ? "Nothing outstanding." : "There are no points in the list yet."));
  $("open-report").href = jobUrl("report.html");
  $("save-report-file").href = jobUrl("report.html");
  $("save-report-file").download = `${job.job}-report.html`;
  if (!reportDirty) renderReportForm();
  $("signoff-rows").replaceChildren(...job.signoffs.map(x => el("tr", {},
    el("td", {}, el("b", {}, x.name), el("div", { cls: "muted" }, [x.role, x.company].filter(Boolean).join(", "))),
    el("td", {}, when(x.ts)),
    el("td", {}, x.summary, x.current ? null : el("div", {}, el("span", { cls: "pill warn" }, "job changed since"))),
    el("td", {}, x.note),
    el("td", { cls: "actions-cell" }, button("Withdraw", ev => busy(ev.target, async () => {
      if (!confirm(`Withdraw the sign-off by ${x.name}? It leaves the report but stays in the job file.`)) return;
      await jobPost("signoff/withdraw", { id: x.id });
      await refresh();
    }))))));
  if (!job.signoffs.length) $("signoff-rows").append(el("tr", {}, el("td", { colSpan: 5, cls: "muted" }, "No sign-offs yet.")));
}

function renderReportForm() {
  const r = job.report;
  const pick = (name, label, checked, value) => el("label", {}, el("input", { type: "checkbox", name, value, checked }), ` ${label}`);
  const snap = (name, value) => {
    const sel = el("select", { name }, el("option", { value: "" }, "(none)"), ...job.snapshots.map(s => el("option", { value: s.id }, `${s.label}, ${when(s.ts)}`)));
    sel.value = job.snapshots.some(s => s.id === value) ? value : "";
    return sel;
  };
  $("report-fields").replaceChildren(
    el("div", { cls: "form-grid" }, ...Object.entries(job.report_details).map(([k, label]) => field(label, text(r[k], { name: k, maxLength: 200 })))),
    field("Notes", el("textarea", { name: "notes", rows: 3, maxLength: 5000, value: r.notes })),
    el("div", {}, el("div", { cls: "card-sub" }, "Include"), el("div", { cls: "check-list" }, ...Object.entries(job.report_sections).map(([k, label]) => pick("sections", label, r.sections.includes(k), k)))),
    ...(job.snapshots.length > 1 ? [el("div", { cls: "form-grid" }, field("Snapshot before", snap("before", r.before)), field("Snapshot after", snap("after", r.after)))] : []),
    ...(job.trends.length ? [el("div", {}, el("div", { cls: "card-sub" }, "Trends to include"),
      el("div", { cls: "check-list" }, ...job.trends.map(t => pick("trends", `${t.name}, ${when(t.started)}`, r.trends.includes(t.id), t.id))))] : []));
}

async function saveReport() {
  const form = new FormData($("report-form"));
  await jobPost("report/save", { report: { ...Object.fromEntries(form), sections: form.getAll("sections"), trends: form.getAll("trends") } });
  reportDirty = false;
  await reload();
  renderReport();
}
// Overrides change without a result being saved, so look again when the tab opens and after Release all
async function freshReport() {
  if (!job || $("tab-report").hidden) return;
  await reload();
  renderReport();
}
document.querySelector("[data-tab=report]").addEventListener("click", () => freshReport().catch(e => toast(e.message, "err")));
$("report-form").oninput = () => { reportDirty = true; };
$("report-form").onsubmit = ev => {
  ev.preventDefault();
  busy(ev.submitter, async () => { await saveReport(); toast("Saved", "ok"); });
};
// The report is made from what is saved, so save first. The tab opens at once or the browser would block it.
for (const id of ["open-report", "save-report-file"]) {
  $(id).onclick = async ev => {
    if (!reportDirty) return;
    ev.preventDefault();
    const tab = id === "open-report" ? window.open("", "_blank") : null;
    try {
      await saveReport();
      if (tab) tab.location = $(id).href; else $(id).click();
    } catch (e) { tab?.close(); toast(e.message, "err"); }
  };
}

$("add-signoff").onclick = () => {
  const name = text("", { maxLength: 120 }), role = text("", { maxLength: 120, placeholder: "Commissioning agent, controls tech..." });
  const company = text(job.report.company, { maxLength: 120 }), note = el("textarea", { rows: 2, maxLength: 1000 });
  openDialog("Record a sign-off", [
    el("p", { cls: "muted flat" }, "This records who accepted the job, when, and what state it was in. The printed report also has lines for signatures by hand."),
    el("div", { cls: "form-grid" }, field("Name", name), field("Role", role), field("Company", company)), field("Note (optional)", note),
  ], [button("Record sign-off", ev => busy(ev.target, async () => {
    const r = await withConfirm("signoff", { name: name.value, role: role.value, company: company.value, note: note.value });
    if (!r) return;
    $("dlg").close();
    await refresh();
    toast("Sign-off recorded", "ok");
  }), "btn-primary")]);
};
