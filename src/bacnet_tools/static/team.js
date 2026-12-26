"use strict";
// Sharing a job through a synced folder. Loaded last and uses the helpers in job.js and closeout.js.

const NEWS = {
  results: ["point result", "point results"], runs: ["test result", "test results"], vavtests: ["VAV test result", "VAV test results"],
  flows: ["airflow", "airflows"], marks: ["checklist mark", "checklist marks"], issue: ["issue", "issues"], list: ["points list", "points list"],
  tests: ["functional test", "functional tests"], checklists: ["checklist", "checklists"], signoffs: ["sign-off", "sign-offs"],
  snapshots: ["snapshot", "snapshots"], trends: ["trend", "trends"],
};
function newsText(news) {
  let settings = 0;
  const parts = [];
  for (const [kind, n] of Object.entries(news)) {
    if (!NEWS[kind]) settings += n;
    else parts.push(kind === "list" ? "a new points list" : `${n} ${NEWS[kind][n === 1 ? 0 : 1]}`);
  }
  if (settings) parts.push(`${settings} ${settings === 1 ? "setting" : "settings"}`);
  return parts.join(", ");
}

async function teamDone(r) {
  await refresh();
  const news = newsText(r.news || {});
  const left = job.team.conflicts.length;
  if (r.problems?.length) toast(r.problems.join(". "), "warn");
  else if (left) toast(`Synced. ${left} ${left === 1 ? "thing needs" : "things need"} a choice under Team`, "warn");
  else toast(news ? `Synced. Received ${news}` : "Synced. Nothing new from the others", "ok");
}
const syncNow = extra => jobPost("team/sync", extra).then(teamDone);

function folderInput(value = "") {
  const input = text(value, { placeholder: "C:\\Users\\you\\Dropbox\\Jobs", id: "team-folder" });
  const hints = el("div", { cls: "row-gap" });
  post("/api/job/team/folders", {}).then(({ folders }) => {
    hints.replaceChildren(...folders.map(f => button(f, () => { input.value = f; input.focus(); })));
  }).catch(() => {}); // only a shortcut
  return [input, hints];
}

function renderTeam() {
  const t = job.team;
  $("sync-now").hidden = !t;
  $("tab-team-btn").textContent = t?.conflicts.length ? `Team (${t.conflicts.length})` : "Team";
  if ($("team-card").contains(document.activeElement) && document.activeElement.tagName === "INPUT") return; // someone is typing
  $("team-card").replaceChildren(...(t ? sharedCard(t) : shareCard()));
  $("team-choices").replaceChildren(...(t?.conflicts || []).map(choiceCard));
}
$("sync-now").onclick = ev => busy(ev.target, () => syncNow());

function shareCard() {
  const [input, hints] = folderInput();
  return [
    el("h2", {}, "Share this job"),
    el("p", {}, "Choose a folder that Dropbox or Google Drive syncs to everyone on the team. Each computer keeps its own copy of the job, so everyone can keep working without a network, and sync when they have one."),
    el("p", { cls: "note warn" }, "The folder will hold controller addresses and test results. Only share it with people who may change this job."),
    field("Shared folder", input), hints,
    el("div", {}, button("Share job", ev => busy(ev.target, async () => {
      await jobPost("team/share", { folder: input.value, initials: needInitials() });
      await refresh();
      toast("Shared. The others can now join it from their list of jobs", "ok");
    }), "btn-primary")),
  ];
}

function sharedCard(t) {
  const who = text(t.who || $("initials").value.trim(), { maxLength: 8, size: 8 });
  const where = text(t.folder);
  return [
    el("div", { cls: "row-between" }, el("h2", {}, "Team"), button("Sync now", ev => busy(ev.target, () => syncNow()), "btn-primary")),
    t.who ? null : el("p", { cls: "note warn" }, "This job file was copied from another computer. Enter your own initials below, then choose Save and sync."),
    el("p", {}, `Last synced ${t.synced ? when(t.synced) : "never"}. Others see your work after you sync and Dropbox or Google Drive has uploaded it.`),
    table(["Who", "Last sent a change"], t.people.map(p => el("tr", {}, el("td", {}, p.me ? `${p.who} (this computer)` : p.who), el("td", {}, when(p.sent))))),
    el("p", { cls: "row-between" },
      el("span", {}, t.leading ? "You keep the points list. Only this computer can change it." : `${t.lead || "Another tech"} keeps the points list, so only they can change it.`),
      t.leading ? null : button("Take over the list", ev => busy(ev.target, () => takeList()))),
    el("p", { cls: "note" }, "Syncing does not show who is commanding equipment right now. Agree on who works on which controllers."),
    el("details", {}, el("summary", {}, "Initials and folder"), el("div", { cls: "stack-gap" },
      field("Initials on this computer", who), field("Shared folder for this job", where),
      el("div", {}, button("Save and sync", ev => busy(ev.target, () => {
        ev.target.focus();
        return syncNow({ initials: who.value, folder: where.value });
      }))))),
  ].filter(Boolean);
}

async function takeList(yes = false) {
  const r = await jobPost("team/list", { confirm: yes });
  if (r.confirm) { if (confirm(r.confirm)) await takeList(true); return; }
  await teamDone(r);
}

function choiceCard(c) {
  return el("div", { cls: "card pad stack-gap" },
    el("h2", {}, c.title), el("p", {}, "This was changed on two computers before they synced. Choose which one to keep for everyone."),
    el("div", { cls: "form-grid" }, ...c.versions.map(v => el("div", { cls: "stack-gap" },
      el("b", {}, `${v.by}, synced ${when(v.ts)}${v.in_use ? " (in use now)" : ""}`),
      el("ul", { cls: "note" }, ...v.lines.map(line => el("li", {}, line))),
      el("div", {}, button("Keep this one", ev => busy(ev.target, async () => teamDone(await jobPost("team/choose", { key: c.key, version: v.id })))))))));
}

// --- Joining, from the list of jobs ---
$("join-job").onclick = () => {
  const [input, hints] = folderInput(localStorage.getItem("team-folder") || "");
  const found = el("div", { cls: "tree-list" });
  const find = async () => {
    const { jobs } = await post("/api/job/team/find", { folder: input.value });
    localStorage.setItem("team-folder", input.value);
    found.replaceChildren(...jobs.map(j => el("div", { cls: "row-between" },
      el("span", {}, el("b", {}, j.name), " ", el("span", { cls: "muted" }, j.error || `shared by ${j.people.join(", ")}`)),
      j.error ? null : j.job
        ? button("Open", ev => busy(ev.target, async () => { $("dlg").close(); await openJob(j.job); }))
        : button("Join", ev => busy(ev.target, async () => {
          const initials = $("initials").value.trim();
          if (!initials) { $("dlg").close(); needInitials(); }
          const r = await post("/api/job/team/join", { folder: j.folder, initials });
          $("dlg").close();
          await openJob(r.job);
          toast("Joined. Choose Sync to send your work and get everyone else's", "ok");
        })))));
    if (!jobs.length) found.append(el("p", { cls: "muted" }, "No shared jobs in that folder yet. If one was just shared, it may still be downloading."));
  };
  openDialog("Join a shared job", [field("Shared folder", input), hints, found], [button("Find jobs", ev => busy(ev.target, find), "btn-primary")], "Close");
};
