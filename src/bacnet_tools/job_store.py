"""Job file persistence adapter: one SQLite file per building (~/.bacnet_tools/jobs/*.bacjob).

Results are only ever added. Removed points stay in the file with their results.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Callable

from .pointlist import format_address
from .profiles import _slug, data_root

SUFFIX = ".bacjob"
FORMAT_VERSION = 1
_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE points (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE results (id INTEGER PRIMARY KEY AUTOINCREMENT, point_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE revisions (rev INTEGER PRIMARY KEY, data TEXT NOT NULL);
"""
# Added after 0.5. Older versions ignore these tables, so FORMAT_VERSION stays the same.
_TEST_TABLES = (
    "CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, test_id INTEGER NOT NULL, data TEXT NOT NULL)",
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
                if version != FORMAT_VERSION:
                    newer = "was made by a newer version of BACnetTools" if version > FORMAT_VERSION else "is not a job file"
                    raise JobError(f"{self.path.name} {newer}")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if write:
                    for statement in _TEST_TABLES:
                        db.execute(statement)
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

    @staticmethod
    def _points(db) -> list[dict]:
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM points ORDER BY pos")]

    @staticmethod
    def _results(db) -> list[dict]:
        rows = db.execute("SELECT id, point_id, data FROM results ORDER BY id")
        return [{**json.loads(data), "id": i, "point_id": pid} for i, pid, data in rows]

    @staticmethod
    def _rows(db, table: str) -> list[dict]:
        """Tests or runs, oldest first. A job made in 0.5 has neither table until it is next written."""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
            return []
        return [{**json.loads(data), "id": i} for i, data in db.execute(f"SELECT id, data FROM {table} ORDER BY id")]

    def info(self) -> dict:
        with self._open() as db:
            return self._meta(db)

    def load(self) -> dict:
        """Everything in the job: `meta`, `points` and `tests` (removed ones too), `results`, `revisions` and `runs`."""
        with self._open() as db:
            return {
                "meta": self._meta(db), "points": self._points(db), "results": self._results(db),
                "revisions": [json.loads(r[0]) for r in db.execute("SELECT data FROM revisions ORDER BY rev DESC")],
                "tests": self._rows(db, "tests"), "runs": self._rows(db, "runs"),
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
            if base_revision is not None and base_revision != meta["revision"]:
                raise JobError("the points list changed after this preview, so preview it again")
            tested = {r[0] for r in db.execute("SELECT DISTINCT point_id FROM results")}
            plan = make_plan(self._points(db), tested)
            if columns:
                self._set(db, columns=columns)
            if not plan["changes"]:
                return {**plan, "revision": meta["revision"]}
            next_id = meta["next_id"]
            for p in plan["points"]:
                if p["id"] is None:
                    p["id"] = f"{meta['uid']}-{next_id}"
                    next_id += 1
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
            }
            cur = db.execute("INSERT INTO results (point_id, data) VALUES (?, ?)", (point_id, json.dumps(saved)))
            if point.get("retest"):
                db.execute("UPDATE points SET data = ? WHERE id = ?", (json.dumps({**point, "retest": ""}), point_id))
            return {**saved, "id": cur.lastrowid, "point_id": point_id}

    def save_test(self, test: dict, test_id: int | None = None) -> int:
        """Add a test, or change one. Names are unique, because results are reported by test name."""
        with self._open(write=True) as db:
            current = [t for t in self._rows(db, "tests") if t.get("active", True)]
            if test_id is not None and not any(t["id"] == test_id for t in current):
                raise JobError("that test is no longer in the job")
            if any(t["name"].casefold() == test["name"].casefold() and t["id"] != test_id for t in current):
                raise JobError(f"there is already a test named {test['name']}")
            data = json.dumps({**test, "active": True})
            if test_id is None:
                return int(db.execute("INSERT INTO tests (data) VALUES (?)", (data,)).lastrowid)
            db.execute("UPDATE tests SET data = ? WHERE id = ?", (data, test_id))
            return test_id

    def remove_test(self, test_id: int) -> None:
        """Take a test off the job. Its runs stay in the file."""
        with self._open(write=True) as db:
            test = next((t for t in self._rows(db, "tests") if t["id"] == test_id and t.get("active", True)), None)
            if test is None:
                raise JobError("that test is no longer in the job")
            db.execute("UPDATE tests SET data = ? WHERE id = ?", (json.dumps({**test, "active": False}), test_id))

    def add_run(self, run: dict) -> int:
        with self._open(write=True) as db:
            return int(db.execute("INSERT INTO runs (test_id, data) VALUES (?, ?)", (run["test_id"], json.dumps(run))).lastrowid)
