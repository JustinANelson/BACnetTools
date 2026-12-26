"""Job file persistence adapter: one SQLite file per building (~/.bacnet_tools/jobs/*.bacjob).

Results are only ever added. Removed points stay in the file with their results.
A failed result raises its issue in the same transaction, so the two cannot disagree.
A job shared with other techs is still one file per computer; `job_sync.py` exchanges the changes.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Callable

from .balance import TARGETS, clean_setup, make_result
from .issues import change_issue, follow_outcome
from .pointlist import format_address, retest_reasons
from .profiles import _slug, data_root, install_id
from .startup import clean_checklist, mark_key
from .teamsync import COPIES, new_row_id
from .vavtest import PARTS

SUFFIX = ".bacjob"
FORMAT_VERSION = 1
SHARED_VERSION = 2  # 0.7 and older must not write to a shared job, because their row numbers would clash
_ID_EPOCH_MS = 1_767_225_600_000  # 2026-01-01. Counting from here keeps row numbers exact in the browser
_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE points (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE results (id INTEGER PRIMARY KEY AUTOINCREMENT, point_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE revisions (rev INTEGER PRIMARY KEY, data TEXT NOT NULL);
"""
# Added after 0.5. Older versions ignore these tables, so FORMAT_VERSION stays the same.
_ADDED_TABLES = (
    "CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, test_id INTEGER NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS issues (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS snapshot_data (snapshot_id INTEGER NOT NULL, controller TEXT NOT NULL, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS trends (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS samples (id INTEGER PRIMARY KEY AUTOINCREMENT, trend_id INTEGER NOT NULL, data TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS samples_by_trend ON samples (trend_id)",
    "CREATE TABLE IF NOT EXISTS signoffs (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS checklists (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS marks (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS flows (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS vavtests (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sync (key TEXT PRIMARY KEY, hash TEXT NOT NULL, versions TEXT NOT NULL, choose INTEGER NOT NULL)",
)


class JobError(ValueError):
    """The job file cannot be used, or the request no longer fits what is in it."""


def jobs_dir() -> Path:
    return data_root() / "jobs"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def list_jobs() -> list[dict]:
    d = jobs_dir()
    out = []
    for p in sorted(d.glob(f"*{SUFFIX}")) if d.is_dir() else []:
        try:
            out.append({"job": p.stem, "name": Job(p.stem).info()["name"], "path": str(p)})
        except (JobError, OSError) as exc:
            out.append({"job": p.stem, "name": p.stem, "path": str(p), "error": str(exc)})
    return out


def create_job(name: str) -> Job:
    name = " ".join(str(name).split())
    if not name:
        raise JobError("enter a job name")
    path = jobs_dir() / f"{_slug(name)}{SUFFIX}"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.touch(exist_ok=False)
    except FileExistsError:
        raise JobError(f"a job file named {path.name} already exists") from None
    db = sqlite3.connect(path, isolation_level=None)
    try:
        meta = {"name": name, "uid": secrets.token_hex(3), "next_id": 1, "revision": 0, "created": _now(),
                "controllers": {}, "columns": {}}
        db.executescript(f"BEGIN; {_SCHEMA} PRAGMA user_version={FORMAT_VERSION}; COMMIT;")
        db.executemany("INSERT INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    finally:
        db.close()
    return Job(path.stem)


class Job:
    """One job file. Every method is one transaction, so nothing is lost if the app is closed."""

    def __init__(self, job: str) -> None:
        self.path = jobs_dir() / f"{_slug(str(job))}{SUFFIX}"
        if not self.path.is_file():
            raise JobError(f"job not found: {job}")

    @contextlib.contextmanager
    def _open(self, *, write: bool = False):
        try:
            db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (FORMAT_VERSION, SHARED_VERSION):
                    newer = "was made by a newer version of BACnetTools" if version > SHARED_VERSION else "is not a job file"
                    raise JobError(f"{self.path.name} {newer}")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if write:
                    had_issues = self._has(db, "issues")
                    for statement in _ADDED_TABLES:
                        db.execute(statement)
                    if not had_issues:
                        self._raise_earlier_failures(db)
                    self._check_copy(db)
                yield db
                if write:
                    db.execute("COMMIT")
            finally:
                db.close()  # rolls back anything uncommitted
        except sqlite3.Error as exc:
            raise JobError(f"{self.path.name}: {exc}") from exc

    @staticmethod
    def _meta(db) -> dict:
        return {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")}

    @staticmethod
    def _set(db, **values) -> None:
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in values.items()])

    # Sharing

    @staticmethod
    def _share(db) -> dict | None:
        """This copy's own settings, if the job is shared with other techs."""
        row = db.execute("SELECT value FROM meta WHERE key = 'share'").fetchone()
        return json.loads(row[0]) if row else None

    def _is_here(self, share: dict) -> bool:
        return (share["install"], share["stem"]) == (install_id(), self.path.stem)

    def _check_copy(self, db) -> None:
        """A job file copied by hand becomes a copy of its own, so two computers never give out the same numbers."""
        share = self._share(db)
        if share and not self._is_here(share):
            self._renumber(db, share)

    def _renumber(self, db, share: dict, taken: set[int] = frozenset()) -> dict:
        copy = share["copy"]
        while copy == share["copy"] or copy in taken:
            copy = secrets.randbelow(COPIES)
        share = {**share, "copy": copy, "install": install_id(), "stem": self.path.stem, "clock": 0,
                 "who": share["who"] if self._is_here(share) else ""}
        self._set(db, share=share)
        return share

    @classmethod
    def _insert(cls, db, table: str, data: dict, **refs) -> int:
        """Add a row. In a shared job its number is one that no other copy gives out."""
        share, values = cls._share(db), {**refs, "data": json.dumps(data)}
        if share:
            highest = db.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]
            values["id"] = new_row_id(time.time_ns() // 1_000_000 - _ID_EPOCH_MS, highest, share["copy"])
        marks = ", ".join("?" * len(values))
        return int(db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", tuple(values.values())).lastrowid)

    @classmethod
    def _points(cls, db) -> list[dict]:
        points = cls._stored_points(db)
        return cls._judge_retests(points, cls._results(db)) if cls._share(db) else points

    @staticmethod
    def _stored_points(db) -> list[dict]:
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM points ORDER BY pos")]

    @staticmethod
    def _judge_retests(points: list[dict], results: list[dict]) -> list[dict]:
        """In a shared job, one tech can test a point while another changes the list.

        So a retest is worked out from the list each result was recorded against, not from the order things arrive.
        """
        last = {r["point_id"]: r for r in results}
        newest: dict[str, int] = {}
        for r in results:
            newest[r["point_id"]] = max(newest.get(r["point_id"], -1), r.get("list_rev", -1))
        out = []
        for p in points:
            r = last.get(p["id"])
            if p.get("retest") and newest.get(p["id"], -1) >= p.get("retest_rev", 0):
                p = {**p, "retest": ""}
            if not p.get("retest") and r and "list_rev" in r:
                p = {**p, "retest": "; ".join(retest_reasons(r, p))}
            out.append(p)
        return out

    @staticmethod
    def _results(db) -> list[dict]:
        rows = db.execute("SELECT id, point_id, data FROM results ORDER BY id")
        return [{**json.loads(data), "id": i, "point_id": pid} for i, pid, data in rows]

    @staticmethod
    def _has(db, table: str) -> bool:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None

    @classmethod
    def _rows(cls, db, table: str) -> list[dict]:
        """Rows of an added table, oldest first. A job made in 0.5 has none of them until it is next written."""
        if not cls._has(db, table):
            return []
        return [{**json.loads(data), "id": i} for i, data in db.execute(f"SELECT id, data FROM {table} ORDER BY id")]

    def info(self) -> dict:
        with self._open() as db:
            return self._meta(db)

    def load(self) -> dict:
        """Everything in the job: `meta`, `points` and `tests` (removed ones too), `results`, `revisions`, `runs` and the rest.

        Snapshots and trends are only listed here; `snapshot_data` and `trend` read their contents.
        """
        with self._open() as db:
            earlier_version = not self._has(db, "issues")
        if earlier_version:  # any write adds the new tables and raises issues for failures already in the file
            with contextlib.suppress(JobError), self._open(write=True):
                pass
        with self._open() as db:
            return {
                "meta": self._meta(db), "points": self._points(db), "results": self._results(db),
                "revisions": [json.loads(r[0]) for r in db.execute("SELECT data FROM revisions ORDER BY rev DESC")],
                "tests": self._rows(db, "tests"), "runs": self._rows(db, "runs"),
                **{t: self._rows(db, t) for t in ("issues", "snapshots", "trends", "signoffs", "checklists", "marks", "flows", "vavtests")},
            }

    def plan(self, make_plan: Callable[[list[dict], set[str]], dict]) -> dict:
        """Preview a revision: `make_plan(points, tested_ids)` runs on the current list."""
        with self._open() as db:
            tested = {r[0] for r in db.execute("SELECT DISTINCT point_id FROM results")}
            return {**make_plan(self._points(db), tested), "revision": self._meta(db)["revision"]}

    def revise(
        self, make_plan: Callable[[list[dict], set[str]], dict], label: str,
        *, base_revision: int | None = None, columns: dict | None = None,
    ) -> dict:
        """Apply a revision, unless the list has changed since `base_revision` was previewed."""
        with self._open(write=True) as db:
            meta = self._meta(db)
            share = meta.get("share")
            if share and meta["lead"]["copy"] != share["copy"]:
                raise JobError(f"{meta['lead']['who'] or 'another tech'} keeps the points list for this job. "
                               "Ask them to change it, or take it over under Team")
            if base_revision is not None and base_revision != meta["revision"]:
                raise JobError("the points list changed after this preview, so preview it again")
            tested = {r[0] for r in db.execute("SELECT DISTINCT point_id FROM results")}
            current = self._points(db)
            plan = make_plan(current, tested)
            if columns:
                self._set(db, columns=columns)
            if not plan["changes"]:
                return {**plan, "revision": meta["revision"]}
            next_id, retest_before = meta["next_id"], {p["id"]: p.get("retest") for p in current}
            prefix = f"{meta['uid']}-{share['copy']:x}" if share else meta["uid"]
            for p in plan["points"]:
                if p["id"] is None:
                    p["id"] = f"{prefix}-{next_id}"
                    next_id += 1
                if p.get("retest") and p["retest"] != retest_before.get(p["id"]):
                    p["retest_rev"] = meta["revision"] + 1
            db.execute("DELETE FROM points")
            db.executemany("INSERT INTO points VALUES (?, ?, ?)",
                           [(p["id"], i, json.dumps(p)) for i, p in enumerate(plan["points"])])
            rev = meta["revision"] + 1
            entry = {"rev": rev, "ts": _now(), "label": label, "counts": plan["counts"], "changes": plan["changes"]}
            db.execute("INSERT INTO revisions VALUES (?, ?)", (rev, json.dumps(entry)))
            self._set(db, revision=rev, next_id=next_id)
            return {**plan, "revision": rev}

    def point(self, point_id: str) -> dict:
        with self._open() as db:
            return self._point(db, point_id)

    @staticmethod
    def _point(db, point_id: str) -> dict:
        row = db.execute("SELECT data FROM points WHERE id = ?", (str(point_id),)).fetchone()
        point = json.loads(row[0]) if row else None
        if point is None or not point.get("active", True):
            raise JobError("that point is no longer in the list")
        return point

    def set_controller(self, name: str, binding: dict | None) -> None:
        with self._open(write=True) as db:
            controllers = self._meta(db)["controllers"]
            if binding is None:
                controllers.pop(name, None)
            else:
                controllers[name] = binding
            self._set(db, controllers=controllers)

    def add_result(self, point_id: str, result: dict, *, address: str) -> dict:
        """Record a result. `address` is what the tech was shown, in case the list changed meanwhile."""
        with self._open(write=True) as db:
            point = self._point(db, point_id)
            if address != format_address(point):
                raise JobError(f"{point['name']} is now {format_address(point) or 'without an address'}, so test it again")
            saved = {
                **result, "ts": _now(), "controller": point["controller"], "name": point["name"],
                "address": format_address(point), "units": point.get("units"), "min": point.get("min"), "max": point.get("max"),
                **{f: point.get(f) for f in ("obj_type", "instance", "device_instance")}, "list_rev": self._meta(db)["revision"],
            }
            row_id = self._insert(db, "results", saved, point_id=point_id)
            if point.get("retest") and not self._share(db):
                db.execute("UPDATE points SET data = ? WHERE id = ?", (json.dumps({**point, "retest": ""}), point_id))
            self._follow_result(db, {**saved, "point_id": point_id})
            return {**saved, "id": row_id, "point_id": point_id}

    def save_test(self, test: dict, test_id: int | None = None) -> int:
        """Add a test, or change one. Names are unique, because results are reported by test name."""
        with self._open(write=True) as db:
            current = [t for t in self._rows(db, "tests") if t.get("active", True)]
            if test_id is not None and not any(t["id"] == test_id for t in current):
                raise JobError("that test is no longer in the job")
            if any(t["name"].casefold() == test["name"].casefold() and t["id"] != test_id for t in current):
                raise JobError(f"there is already a test named {test['name']}")
            return self._put(db, "tests", {**test, "active": True}, test_id)

    def remove_test(self, test_id: int) -> None:
        """Take a test off the job. Its runs stay in the file."""
        with self._open(write=True) as db:
            test = next((t for t in self._rows(db, "tests") if t["id"] == test_id and t.get("active", True)), None)
            if test is None:
                raise JobError("that test is no longer in the job")
            db.execute("UPDATE tests SET data = ? WHERE id = ?", (json.dumps({**test, "active": False}), test_id))

    def add_run(self, run: dict) -> int:
        with self._open(write=True) as db:
            run_id = self._insert(db, "runs", run, test_id=run["test_id"])
            self._follow_run(db, run)
            return run_id

    # Issues

    @classmethod
    def _raise_earlier_failures(cls, db) -> None:
        points = {p["id"] for p in cls._points(db) if p.get("active", True)}
        for r in {r["point_id"]: r for r in cls._results(db) if r["point_id"] in points}.values():
            cls._follow_result(db, r)
        tests = {t["id"] for t in cls._rows(db, "tests") if t.get("active", True)}
        for r in {(r["test_id"], r["controller"]): r for r in cls._rows(db, "runs") if r["test_id"] in tests}.values():
            cls._follow_run(db, r)

    # What each kind of result says to its issue

    @staticmethod
    def _result_outcome(r: dict) -> dict:
        return {"key": f"point:{r['point_id']}", "controller": r["controller"], "what": r["name"], "outcome": r["outcome"],
                "note": r.get("note") or "", "initials": r["initials"], "ts": r["ts"]}

    @staticmethod
    def _run_outcome(r: dict) -> dict:
        return {"key": f"test:{r['test_id']}:{r['controller']}", "controller": r["controller"], "what": r["name"],
                "outcome": r["outcome"], "note": r["detail"], "initials": r["initials"], "ts": r["ts"]}

    @staticmethod
    def _mark_outcome(m: dict, what: str) -> dict:
        return {"key": f"startup:{mark_key(m['checklist'], m['item'], m['equipment'])}", "controller": m["equipment"], "what": what,
                "outcome": m["outcome"], "note": m["note"], "initials": m["initials"], "ts": m["ts"]}

    @staticmethod
    def _flow_outcome(r: dict) -> dict:
        return {"key": f"balance:{r['target']}:{r['controller']}", "controller": r["controller"],
                "what": f"{TARGETS[r['target']]} airflow", "outcome": r["outcome"],
                "note": "; ".join(x for x in (r["detail"], r["note"]) if x), "initials": r["initials"], "ts": r["ts"]}

    @staticmethod
    def _vav_outcome(r: dict) -> dict:
        return {"key": f"vav:{r['part']}:{r['controller']}", "controller": r["controller"], "what": PARTS[r["part"]],
                "outcome": r["outcome"], "note": r["detail"], "initials": r["initials"], "ts": r["ts"]}

    @classmethod
    def _follow_result(cls, db, r: dict) -> None:
        cls._follow(db, **cls._result_outcome(r))

    @classmethod
    def _follow_run(cls, db, r: dict) -> None:
        cls._follow(db, **cls._run_outcome(r))

    @classmethod
    def _follow(cls, db, *, key: str, **result) -> None:
        issue = next((i for i in cls._rows(db, "issues") if i["key"] == key), None)
        changed = follow_outcome(issue, key=key, **result)
        if changed is not None:
            cls._put(db, "issues", changed, issue["id"] if issue else None)

    @classmethod
    def _put(cls, db, table: str, data: dict, row_id: int | None = None) -> int:
        data = {k: v for k, v in data.items() if k != "id"}
        if row_id is None:
            share = cls._share(db)
            if share and table == "issues":  # row numbers in a shared job are too long to say aloud
                share["issues"] += 1
                cls._set(db, share=share)
                data["no"] = f"{share['who'] or 'X'}-{share['issues']}"
            return cls._insert(db, table, data)
        db.execute(f"UPDATE {table} SET data = ? WHERE id = ?", (json.dumps(data), row_id))
        return row_id

    @classmethod
    def _one(cls, db, table: str, row_id: int, what: str) -> dict:
        row = next((r for r in cls._rows(db, table) if r["id"] == int(row_id)), None)
        if row is None:
            raise JobError(f"that {what} is no longer in the job")
        return row

    def save_issue(self, given: dict, initials: str, issue_id: int | None = None) -> int:
        with self._open(write=True) as db:
            old = self._one(db, "issues", issue_id, "issue") if issue_id is not None else None
            return self._put(db, "issues", change_issue(old, given, initials, _now()), issue_id)

    # Startup

    def save_checklist(self, given: dict, checklist_id: int | None = None) -> int:
        with self._open(write=True) as db:
            current = [c for c in self._rows(db, "checklists") if c["active"]]
            old = next((c for c in current if c["id"] == checklist_id), None)
            if checklist_id is not None and old is None:
                raise JobError("that checklist is no longer in the job")
            new = clean_checklist(given, old)
            if any(c["name"].casefold() == new["name"].casefold() and c is not old for c in current):
                raise JobError(f"there is already a checklist named {new['name']}")
            return self._put(db, "checklists", {**new, "active": True}, checklist_id)

    def remove_checklist(self, checklist_id: int) -> None:
        """Take a checklist off the job. What was marked stays in the file."""
        with self._open(write=True) as db:
            self._put(db, "checklists", {**self._one(db, "checklists", checklist_id, "checklist"), "active": False}, checklist_id)

    def add_marks(self, checklist_id: int, item_id: int, units: list[str], *, outcome: str, note: str, initials: str) -> None:
        """Mark one checklist item on one or more units. A problem raises an issue, and Done closes it."""
        with self._open(write=True) as db:
            checklist = self._one(db, "checklists", checklist_id, "checklist")
            item = next((i for i in checklist["items"] if i["id"] == item_id), None)
            if item is None or not checklist["active"]:
                raise JobError("that item is no longer in the checklist")
            mark = {"checklist": checklist_id, "item": item_id, "outcome": outcome, "note": note, "initials": initials, "ts": _now()}
            for unit in units:
                self._put(db, "marks", {**mark, "equipment": unit})
                self._follow(db, **self._mark_outcome({**mark, "equipment": unit}, item["text"]))

    def save_equipment(self, units: list[dict], *, keep_blank: bool) -> None:
        """Add units, or change their type and location. `keep_blank` leaves a field alone when nothing was given for it."""
        with self._open(write=True) as db:
            equipment = self._meta(db).get("equipment", {})
            known = {n.casefold(): n for n in (*equipment, *(p["controller"] for p in self._points(db) if p.get("active", True)))}
            for u in units:
                name = known.setdefault(u["name"].casefold(), u["name"])
                old = equipment.get(name, {})
                equipment[name] = {f: u[f] or (old.get(f, "") if keep_blank else "") for f in ("type", "location")}
            self._set(db, equipment=equipment)

    def remove_equipment(self, name: str) -> None:
        with self._open(write=True) as db:
            equipment = self._meta(db).get("equipment", {})
            equipment[name] = {**equipment.get(name, {}), "removed": True}
            self._set(db, equipment=equipment)

    def set_device(self, controller: str, device: dict) -> dict:
        """Keep what a controller said about itself. One that is silent now keeps what it said before."""
        with self._open(write=True) as db:
            devices = self._meta(db).get("devices", {})
            old = devices.get(controller, {})
            devices[controller] = {**(old if old.get("instance") == device["instance"] else {}), **device, "ts": _now()}
            self._set(db, devices=devices)
            return devices[controller]

    # Balancing

    def save_balance_setup(self, setup: dict) -> None:
        with self._open(write=True) as db:
            self._set(db, balance_setup=setup)

    def save_tags(self, changes: dict[str, str | None]) -> None:
        """Tag points by name. None forgets a tag, so the suggestion applies again."""
        with self._open(write=True) as db:
            tags = {**self._meta(db).get("tags", {}), **changes}
            self._set(db, tags={name: role for name, role in tags.items() if role is not None})

    def save_generic(self, own: dict[str, list[str]], kept: set[str]) -> None:
        """Change the generic points list. Names matched to a point that is gone go back to their suggestion."""
        with self._open(write=True) as db:
            tags = self._meta(db).get("tags", {})
            self._set(db, generic=own, tags={name: role for name, role in tags.items() if not role or role in kept})

    def save_designs(self, designs: dict[str, dict]) -> None:
        """Set design airflows. Controllers that are not given keep theirs."""
        with self._open(write=True) as db:
            self._set(db, designs={**self._meta(db).get("designs", {}), **designs})

    def add_flow(self, controller: str, raw: dict, initials: str) -> dict:
        """Record a measured airflow. One outside the tolerance raises an issue, and a good one closes it."""
        with self._open(write=True) as db:
            meta = self._meta(db)
            design = meta.get("designs", {}).get(controller, {})
            if raw.get("design") != design.get(str(raw.get("target"))):
                raise JobError(f"the design airflow for {controller} was changed, so check it and measure again")
            result = make_result(clean_setup(meta.get("balance_setup", {})), design, raw)
            saved = {**result, "controller": controller, "initials": initials, "ts": _now()}
            row_id = self._put(db, "flows", saved)
            self._follow(db, **self._flow_outcome(saved))
            return {**saved, "id": row_id}

    # VAV tests

    def save_vav_settings(self, settings: dict) -> None:
        with self._open(write=True) as db:
            self._set(db, vav_settings=settings)

    def add_vav_results(self, results: list[dict]) -> None:
        """Record the tests of one box. A failed one raises an issue, and passing it closes the issue."""
        with self._open(write=True) as db:
            for r in results:
                self._put(db, "vavtests", r)
                self._follow(db, **self._vav_outcome(r))

    # Snapshots and trends

    def add_snapshot(self, label: str, initials: str, total: int) -> int:
        with self._open(write=True) as db:
            return self._put(db, "snapshots", {"label": label, "initials": initials, "ts": _now(), "total": total, "controllers": []})

    def add_snapshot_data(self, snapshot_id: int, controller: str, snap: dict) -> None:
        """Add one controller. `snap` holds its `points`, or an `error` if it could not be read."""
        with self._open(write=True) as db:
            head = self._one(db, "snapshots", snapshot_id, "snapshot")
            db.execute("INSERT INTO snapshot_data VALUES (?, ?, ?)", (snapshot_id, controller, json.dumps(snap)))
            head["controllers"].append({
                "name": controller, "points": len(snap.get("points") or []), "error": snap.get("error") or "",
                "complete": bool(snap.get("complete")),
            })
            self._put(db, "snapshots", head, snapshot_id)

    def snapshot_data(self, snapshot_id: int) -> dict[str, dict]:
        with self._open() as db:
            self._one(db, "snapshots", snapshot_id, "snapshot")
            rows = db.execute("SELECT controller, data FROM snapshot_data WHERE snapshot_id = ?", (int(snapshot_id),))
            return {name: json.loads(data) for name, data in rows}

    def add_trend(self, trend: dict) -> int:
        with self._open(write=True) as db:
            return self._put(db, "trends", {**trend, "started": _now(), "ended": "", "reason": ""})

    def add_sample(self, trend_id: int, t: float, values: list) -> None:
        with self._open(write=True) as db:
            db.execute("INSERT INTO samples (trend_id, data) VALUES (?, ?)", (trend_id, json.dumps({"t": t, "ts": _now(), "v": values})))

    def end_trend(self, trend_id: int, reason: str) -> None:
        with self._open(write=True) as db:
            self._put(db, "trends", {**self._one(db, "trends", trend_id, "trend"), "ended": _now(), "reason": reason}, trend_id)

    def trend(self, trend_id: int) -> tuple[dict, list[dict]]:
        with self._open() as db:
            head = self._one(db, "trends", trend_id, "trend")
            rows = db.execute("SELECT data FROM samples WHERE trend_id = ? ORDER BY id", (int(trend_id),))
            return head, [json.loads(r[0]) for r in rows]

    def remove_recording(self, kind: str, row_id: int) -> None:
        """Delete a snapshot or a trend. Unlike results, these only copy what a controller showed."""
        table, contents, column = {
            "snapshot": ("snapshots", "snapshot_data", "snapshot_id"), "trend": ("trends", "samples", "trend_id"),
        }[kind]
        with self._open(write=True) as db:
            self._one(db, table, row_id, kind)
            db.execute(f"DELETE FROM {contents} WHERE {column} = ?", (int(row_id),))
            db.execute(f"DELETE FROM {table} WHERE id = ?", (int(row_id),))

    # Report

    def save_report(self, details: dict) -> None:
        with self._open(write=True) as db:
            self._set(db, report=details)

    def add_signoff(self, signoff: dict) -> int:
        with self._open(write=True) as db:
            return self._put(db, "signoffs", {**signoff, "ts": _now(), "withdrawn": ""})

    def withdraw_signoff(self, signoff_id: int) -> None:
        """Take a sign-off out of the report. It stays in the file."""
        with self._open(write=True) as db:
            self._put(db, "signoffs", {**self._one(db, "signoffs", signoff_id, "sign-off"), "withdrawn": _now()}, signoff_id)
