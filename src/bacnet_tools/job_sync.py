"""Sharing a job between techs through a synced folder, such as Dropbox or Google Drive (I/O adapter).

Every computer works on its own job file. In the shared folder each copy writes only its own
file, which holds everything that copy knows, and reads the others. No file ever has two
writers, so a sync service has nothing to conflict over. `teamsync.py` holds the merge rules.
"""

from __future__ import annotations

import contextlib
import datetime
import gzip
import hashlib
import json
import os
import secrets
import sqlite3
import time
import zlib
from pathlib import Path

from . import __version__
from .functest import describe_step
from .job_store import FORMAT_VERSION, SHARED_VERSION, Job, JobError, create_job, list_jobs
from .profiles import _slug, install_id
from .teamsync import (
    COPIES,
    FILE_FORMAT,
    LIST,
    MAPS,
    ROW_TABLES,
    SINGLES,
    canonical,
    check_file,
    describe,
    merge_versions,
    must_choose,
    next_version,
    resolve,
    title,
)

SUFFIX = ".bacsync"
MAX_BYTES = 400_000_000  # unpacked
BACKUPS = 5
_REFS = {"results": "point_id", "runs": "test_id"}
_CONTENTS = {"snapshots": ("snapshot_data", "snapshot_id"), "trends": ("samples", "trend_id")}


def _utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def _when(ts: str) -> float:
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except (ValueError, OSError, OverflowError):
        return 0.0


def _hash(data: object) -> str:
    """Enough to notice a change. A removed record has none."""
    return "" if data is None else hashlib.sha256(canonical(data).encode()).hexdigest()[:20]


# --- The shared folder ------------------------------------------------------

def suggest_folders() -> list[str]:
    """Synced folders on this computer, where that can be told."""
    found = [Path.home() / "Dropbox"]
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")):
        if base:
            with contextlib.suppress(OSError, ValueError, AttributeError):
                info = json.loads((Path(base) / "Dropbox" / "info.json").read_text(encoding="utf-8"))
                found += [Path(a["path"]) for a in info.values() if isinstance(a, dict) and a.get("path")]
    if os.name == "nt":
        found += [Path("G:/My Drive"), Path("G:/Shared drives")]
    out: list[str] = []
    for p in found:
        with contextlib.suppress(OSError):
            if p.is_dir() and str(p) not in out:
                out.append(str(p))
    return out


def _folder(text: str) -> Path:
    text = str(text or "").strip().strip('"')
    if not text:
        raise JobError("enter the shared folder")
    path = Path(text)
    if not path.is_absolute():
        raise JobError("enter the full path of the shared folder, such as C:\\Users\\you\\Dropbox\\Jobs")
    if not path.is_dir():
        raise JobError(f"{path} cannot be reached. Check the path, and that Dropbox or Google Drive is running")
    return path


def _initials(who: object) -> str:
    text = " ".join(str(who or "").split())[:8]
    if not text:
        raise JobError("enter your initials")
    return text


def _file_name(copy: int) -> str:
    return f"{copy:04x}{SUFFIX}"


def _read_file(path: Path) -> dict:
    with gzip.open(path) as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("is too large")
    return check_file(json.loads(raw))


def _read_all(folder: Path, uid: str | None = None) -> tuple[list[dict], list[str]]:
    """Every copy's file, and what could not be read. A duplicate made by the sync service is read like any other."""
    files, problems = [], []
    for path in sorted(folder.glob(f"*{SUFFIX}")):
        try:
            payload = _read_file(path)
        except (OSError, EOFError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
            problems.append(f"{path.name} could not be read. It may still be downloading, so sync again later")
        except (ValueError, RecursionError) as exc:
            problems.append(f"{path.name} {exc}")
        else:
            if uid is None or payload["uid"] == uid:
                files.append(payload)
            else:
                problems.append(f"{path.name} belongs to another job")
    return files, problems


def _write_file(folder: Path, payload: dict) -> None:
    folder.mkdir(exist_ok=True)
    path = folder / _file_name(payload["copy"])
    part = folder / f"~{path.stem}.tmp"  # Dropbox does not sync names like this
    with open(part, "wb") as f:
        f.write(gzip.compress(canonical(payload).encode(), mtime=0))
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(6):
        try:
            os.replace(part, path)
            return
        except PermissionError:  # the sync service has it open
            if attempt == 5:
                part.unlink(missing_ok=True)
                raise JobError(f"{path.name} is in use by the sync service, so sync again in a moment") from None
            time.sleep(0.1 * (attempt + 1))


def _local_jobs() -> dict[str, str]:
    """Jobs on this computer by their permanent id."""
    return {Job(j["job"]).info()["uid"]: j["job"] for j in list_jobs() if not j.get("error")}


def find_shared(folder: str) -> list[dict]:
    """Jobs in a shared folder, and which ones this computer already has."""
    have, out, root = _local_jobs(), [], _folder(folder)
    for sub in [root, *sorted(p for p in root.iterdir() if p.is_dir())]:
        if next(sub.glob(f"*{SUFFIX}"), None) is None:
            continue
        files, problems = _read_all(sub)
        if not files:
            out.append({"folder": str(sub), "name": sub.name, "people": [], "job": None, "error": problems[0]})
            continue
        newest = max(files, key=lambda f: _when(f["sent"]))
        out.append({"folder": str(sub), "name": newest["name"], "people": sorted({f["who"] for f in files}),
                    "job": have.get(newest["uid"]), "error": ""})
    return out


# --- Records in the job file ------------------------------------------------

def _issue_key(issue: dict) -> str:
    """Issues about the same point or test are one issue, whichever computer raised it."""
    return f"issue/{issue['key'] or '#' + str(issue['id'])}"


def _records(db) -> dict[str, object]:
    """Everything that is shared, by record."""
    out: dict[str, object] = {}
    for table in ROW_TABLES:
        ref = _REFS.get(table)
        for row_id, about, data in db.execute(f"SELECT id, {ref or 'NULL'}, data FROM {table} ORDER BY id").fetchall():
            record: dict = {"data": json.loads(data)}
            if ref:
                record["ref"] = about
            if table == "snapshots":
                rows = db.execute("SELECT controller, data FROM snapshot_data WHERE snapshot_id = ? ORDER BY rowid", (row_id,))
                record["rows"] = [[name, json.loads(d)] for name, d in rows]
            elif table == "trends":
                rows = db.execute("SELECT data FROM samples WHERE trend_id = ? ORDER BY id", (row_id,))
                record["rows"] = [json.loads(d) for (d,) in rows]
            out[f"{table}/{row_id}"] = record
    for issue in Job._rows(db, "issues"):
        out[_issue_key(issue)] = issue
    meta = Job._meta(db)
    for name in MAPS:
        out.update({f"{name}/{k}": v for k, v in meta.get(name, {}).items() if k})
    out.update({f"one/{name}": meta[name] for name in SINGLES if name in meta})
    if "lead" in meta:  # a job that is just being joined has no list yet
        out[LIST] = {
            "points": Job._stored_points(db),
            "revisions": [json.loads(d) for (d,) in db.execute("SELECT data FROM revisions ORDER BY rev")],
            **{f: meta[f] for f in ("revision", "next_id", "columns", "lead")},
        }
    return out


def _apply(db, key: str, data) -> None:
    """Make the job file hold this version of a record."""
    kind, _, name = key.partition("/")
    if kind in ROW_TABLES:
        _apply_row(db, kind, int(name), data)
    elif kind == "issue":
        for old in Job._rows(db, "issues"):
            if _issue_key(old) == key:
                db.execute("DELETE FROM issues WHERE id = ?", (old["id"],))
        if data is not None:
            text = json.dumps({k: v for k, v in data.items() if k != "id"})
            db.execute("INSERT INTO issues (id, data) VALUES (?, ?)", (data["id"], text))
    elif kind == LIST:
        if data is None:
            raise JobError("the shared points list is missing")
        db.execute("DELETE FROM points")
        db.execute("DELETE FROM revisions")
        db.executemany("INSERT INTO points VALUES (?, ?, ?)", [(p["id"], i, json.dumps(p)) for i, p in enumerate(data["points"])])
        db.executemany("INSERT INTO revisions VALUES (?, ?)", [(r["rev"], json.dumps(r)) for r in data["revisions"]])
        Job._set(db, **{f: data[f] for f in ("revision", "next_id", "columns", "lead")})
    elif kind == "one":
        if data is None:
            db.execute("DELETE FROM meta WHERE key = ?", (name,))
        else:
            Job._set(db, **{name: data})
    else:
        entries = Job._meta(db).get(kind, {})
        if data is None:
            entries.pop(name, None)
        else:
            entries[name] = data
        Job._set(db, **{kind: entries})


def _apply_row(db, table: str, row_id: int, data: dict | None) -> None:
    if table in _CONTENTS:
        contents, column = _CONTENTS[table]
        db.execute(f"DELETE FROM {contents} WHERE {column} = ?", (row_id,))
    db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
    if data is None:
        return
    if table in _REFS:
        db.execute(f"INSERT INTO {table} (id, {_REFS[table]}, data) VALUES (?, ?, ?)", (row_id, data["ref"], json.dumps(data["data"])))
    else:
        db.execute(f"INSERT INTO {table} (id, data) VALUES (?, ?)", (row_id, json.dumps(data["data"])))
    if table == "snapshots":
        db.executemany("INSERT INTO snapshot_data VALUES (?, ?, ?)", [(row_id, c, json.dumps(d)) for c, d in data["rows"]])
    elif table == "trends":
        db.executemany("INSERT INTO samples (trend_id, data) VALUES (?, ?)", [(row_id, json.dumps(s)) for s in data["rows"]])


def _saved(db) -> dict[str, tuple[str, list[dict]]]:
    return {k: (h, json.loads(v)) for k, h, v in db.execute("SELECT key, hash, versions FROM sync")}


def _full(versions: list[dict], data) -> list[dict]:
    """Versions with their contents. A record with only one version keeps them in its own table."""
    return [{**x, "data": x["data"] if "data" in x else data} for x in versions]


def _keep(db, key: str, versions: list[dict], shown) -> None:
    choose = len(versions) > 1 and must_choose(key, versions)
    if len(versions) == 1 and versions[0]["data"] is not None:
        versions = [{k: v for k, v in versions[0].items() if k != "data"}]
    db.execute("INSERT OR REPLACE INTO sync VALUES (?, ?, ?, ?)", (key, _hash(shown), json.dumps(versions), int(choose)))


def _stamp(db) -> None:
    """Mark everything that changed in this copy since the last time."""
    now, saved = _records(db), _saved(db)
    changed = [k for k in now.keys() | saved.keys() if _hash(now.get(k)) != (saved[k][0] if k in saved else None)]
    if not changed:
        return
    share, ts = Job._share(db), _utc()
    share["clock"] += 1
    for key in changed:
        mark = next_version(saved[key][1] if key in saved else [], share["copy"], share["clock"], by=share["who"], ts=ts)
        _keep(db, key, [{**mark, "data": now.get(key)}], now.get(key))
    Job._set(db, share=share)


def _merge(db, files: list[dict]) -> dict[str, int]:
    """Take in the other copies' versions. Returns how many records of each kind changed here."""
    now, saved = _records(db), _saved(db)
    arrived: dict[str, list[dict]] = {}
    for f in files:
        for key, versions in f["records"].items():
            arrived.setdefault(key, []).extend(versions)
    news: dict[str, int] = {}
    for key in sorted(arrived):
        shown_before, old = saved.get(key, ("", []))
        have = {canonical(x["v"]) for x in old}
        if {canonical(x["v"]) for x in arrived[key]} <= have:
            continue
        merged = merge_versions([*_full(old, now.get(key)), *arrived[key]], _when)
        if {canonical(x["v"]) for x in merged} == have:
            continue
        shown = resolve(key, merged, _when)
        if _hash(shown) != shown_before:
            _apply(db, key, shown)
            kind = key.split("/", 1)[0]
            news[kind] = news.get(kind, 0) + 1
        _keep(db, key, merged, shown)
    return news


def _latest_outcomes(db) -> list[dict]:
    """The last result of everything that can raise an issue."""
    points = {p["id"] for p in Job._stored_points(db) if p.get("active", True)}
    tests = {t["id"] for t in Job._rows(db, "tests") if t.get("active", True)}
    items = {(c["id"], i["id"]): i["text"] for c in Job._rows(db, "checklists") if c["active"] for i in c["items"]}
    found = [
        *(Job._result_outcome(r) for r in Job._results(db) if r["point_id"] in points),
        *(Job._run_outcome(r) for r in Job._rows(db, "runs") if r["test_id"] in tests),
        *(Job._mark_outcome(m, items[m["checklist"], m["item"]]) for m in Job._rows(db, "marks") if (m["checklist"], m["item"]) in items),
        *(Job._flow_outcome(r) for r in Job._rows(db, "flows")),
        *(Job._vav_outcome(r) for r in Job._rows(db, "vavtests")),
    ]
    return list({o["key"]: o for o in found}.values())


def _settle_issues(db) -> None:
    """A result from one computer can open or close an issue that only another one had."""
    logs = {i["key"]: i["log"] for i in Job._rows(db, "issues") if i["key"]}
    for r in _latest_outcomes(db):
        log = logs.get(r["key"], [])
        counted = any((e["ts"], e["initials"]) == (r["ts"], r["initials"]) for e in log)
        if not counted and not (log and _when(log[-1]["ts"]) > _when(r["ts"])):
            Job._follow(db, **r)


# --- Sharing, joining and syncing -------------------------------------------

def _backup(job: Job) -> None:
    """Keep a copy of the job from before the first sync of each day."""
    folder = job.path.parent / "backups"
    folder.mkdir(exist_ok=True)
    path = folder / f"{job.path.stem}.{datetime.date.today().isoformat()}.bak"
    if path.exists():
        return
    part = path.with_suffix(".part")
    source, target = sqlite3.connect(job.path), sqlite3.connect(part)
    try:
        source.backup(target)
    except sqlite3.Error as exc:
        raise JobError(f"no backup could be made, so nothing was synced: {exc}") from exc
    finally:
        source.close()
        target.close()
    os.replace(part, path)
    for old in sorted(folder.glob(f"{job.path.stem}.????-??-??.bak"))[:-BACKUPS]:
        old.unlink(missing_ok=True)


def _new_share(job: Job, folder: Path, who: str, files: list[dict]) -> dict:
    taken = {f["copy"] for f in files}
    copy = secrets.choice([c for c in range(COPIES) if c not in taken])
    return {"copy": copy, "install": install_id(), "stem": job.path.stem, "who": who, "clock": 0, "folder": str(folder),
            "issues": 0, "synced": "", "people": []}


def _check_who(who: str, files: list[dict], copy: int | None) -> None:
    """Initials say who changed what, so two computers cannot use the same ones."""
    if any(f["who"].casefold() == who.casefold() and f["copy"] != copy for f in files):
        raise JobError(f"{who} is already used on another computer for this job. Use something different, such as {who[:7]}2")


def share_job(job: Job, folder: str, who: str) -> dict:
    """Put a job in a shared folder. The tech who shares it keeps the points list."""
    who, meta = _initials(who), job.load()["meta"]
    if "share" in meta:
        raise JobError("this job is already shared")
    target = _folder(folder) / f"{_slug(meta['name'])}-{meta['uid']}"
    if target.exists():
        raise JobError("this job is already in that folder. Join it from the list of jobs instead")
    share = _new_share(job, target, who, [])
    with job._open(write=True) as db:
        Job._set(db, share=share, lead={"copy": share["copy"], "who": who})
        db.execute(f"PRAGMA user_version={SHARED_VERSION}")
    try:
        return sync_job(job)
    except Exception:
        with job._open(write=True) as db:  # nobody has it yet, so it is an ordinary job again
            db.execute("DELETE FROM meta WHERE key IN ('share', 'lead')")
            db.execute("DELETE FROM sync")
            db.execute(f"PRAGMA user_version={FORMAT_VERSION}")
        raise


def join_job(folder: str, who: str) -> str:
    """Start working on a job that someone else shared. Returns the new local job."""
    who, target = _initials(who), _folder(folder)
    files, problems = _read_all(target)
    if problems:  # starting without someone's work is worse than waiting
        raise JobError(problems[0])
    if not files:
        raise JobError("there is no shared job in that folder")
    if len({f["uid"] for f in files}) > 1:
        raise JobError("that folder has files from more than one job")
    first = max(files, key=lambda f: _when(f["sent"]))
    have = _local_jobs()
    if first["uid"] in have:
        raise JobError(f"this computer already has that job, as {have[first['uid']]}")
    _check_who(who, files, None)
    job = None
    for n in range(1, 100):
        with contextlib.suppress(JobError):
            job = create_job(first["name"] if n == 1 else f"{first['name']} {n}")
            break
    if job is None:
        raise JobError(f"there are too many jobs named {first['name']}")
    try:
        with job._open(write=True) as db:
            Job._set(db, name=first["name"], uid=first["uid"], created=first["created"], share=_new_share(job, target, who, files))
            db.execute(f"PRAGMA user_version={SHARED_VERSION}")
        sync_job(job)
    except Exception:
        job.path.unlink(missing_ok=True)  # made a moment ago, and only holds what is in the shared folder
        raise
    return job.path.stem


def sync_job(job: Job, *, who: str | None = None, folder: str | None = None) -> dict:
    """Send this copy's changes and take in everyone else's."""
    meta = job.info()
    share = meta.get("share")
    if not share:
        raise JobError("this job is not shared")
    target = _folder(folder) if folder else Path(share["folder"])
    if not target.is_dir():
        _folder(str(target.parent))  # says so if the synced folder itself is missing
        if share["synced"]:
            raise JobError(f"{target} is gone. If it was moved, enter where it is now")
    files, problems = _read_all(target, meta["uid"])
    if folder and not files:
        raise JobError("that folder does not have this job in it")
    own = _file_name(share["copy"])
    if (target / own).exists() and not any(f["copy"] == share["copy"] for f in files):
        raise JobError(f"{own} is this computer's own file, and it could not be read. Try again soon. "
                       "If it stays that way, delete it from the shared folder and it will be written again")
    _backup(job)
    with job._open(write=True) as db:  # everything in here happens, or none of it
        share = Job._share(db)
        mine = sorted((f for f in files if f["copy"] == share["copy"]), key=lambda f: f["clock"])
        # Our file is ahead of us if an old backup was put back, and not ours if two copies drew the same number
        if any(f["clock"] > share["clock"] or f["install"] != share["install"] for f in mine):
            share, mine = job._renumber(db, share, {f["copy"] for f in files}), []
            if who is None:
                who = f"{share['who'][:7]}2" if share["who"] else None
        if who is not None or not share["who"]:
            if not who:
                raise JobError("this job file was copied from another computer. Enter your initials under Team, then sync")
            share["who"] = _initials(who)
            _check_who(share["who"], files, share["copy"])
        Job._set(db, share={**share, "folder": str(target)})
        _stamp(db)
        news = _merge(db, files)
        _settle_issues(db)
        equipment = Job._meta(db).get("equipment")
        if equipment:  # so every copy lists it in the same order
            Job._set(db, equipment=dict(sorted(equipment.items())))
        _stamp(db)
        share, now, sent = Job._share(db), _records(db), _utc()
        payload = {
            "app": "BACnetTools", "format": FILE_FORMAT, "version": __version__, "uid": meta["uid"], "name": meta["name"],
            "created": meta["created"], **{f: share[f] for f in ("copy", "install", "who", "clock")}, "sent": sent,
            "records": {k: _full(versions, now.get(k)) for k, (_h, versions) in _saved(db).items()},
        }
        same = bool(mine) and mine[-1]["who"] == share["who"] and canonical(mine[-1]["records"]) == canonical(payload["records"])
        people = {f["copy"]: {"who": f["who"], "sent": f["sent"], "me": False} for f in sorted(files, key=lambda f: _when(f["sent"]))}
        people[share["copy"]] = {"who": share["who"], "sent": mine[-1]["sent"] if same else sent, "me": True}
        Job._set(db, share={**share, "synced": sent, "people": sorted(people.values(), key=lambda p: (not p["me"], p["who"].casefold()))})
    if not same:
        _write_file(target, payload)
    return {"news": news, "sent": not same, "problems": problems}


def take_list(job: Job) -> None:
    """Make this copy the one that changes the points list."""
    with job._open(write=True) as db:
        share = Job._share(db)
        if not share:
            raise JobError("this job is not shared")
        Job._set(db, lead={"copy": share["copy"], "who": share["who"]})


def choose(job: Job, key: str, version: str) -> None:
    """Settle a record that two people changed separately."""
    with job._open(write=True) as db:
        shown, versions = _saved(db).get(key, ("", []))
        if not Job._share(db) or len(versions) < 2:
            raise JobError("that has already been settled")
        if _hash(_records(db).get(key)) != shown:
            raise JobError("this was changed here since the last sync, so sync first")
        picked = next((x for x in versions if canonical(x["v"]) == version), None)
        if picked is None:
            raise JobError("that version has been replaced, so look again")
        _apply(db, key, picked["data"])
        share = Job._share(db)
        share["clock"] += 1
        mark = next_version(versions, share["copy"], share["clock"], by=share["who"], ts=_utc())
        _keep(db, key, [{**mark, "data": picked["data"]}], picked["data"])
        Job._set(db, share=share)


def team_status(job: Job) -> dict | None:
    """What the Team page shows. None if the job is not shared."""
    with job._open() as db:
        share = Job._share(db)
        if not share:
            return None
        lead = Job._meta(db).get("lead") or {"copy": None, "who": ""}
        rows = db.execute("SELECT key, versions FROM sync WHERE choose = 1 ORDER BY key").fetchall()
    conflicts = []
    for key, text in rows:
        versions = json.loads(text)
        conflicts.append({"key": key, "title": title(key, versions), "versions": [
            {"id": canonical(x["v"]), "by": x["by"], "ts": x["ts"], "lines": describe(key, x["data"], describe_step), "in_use": n == 0}
            for n, x in enumerate(versions)]})
    return {**{f: share[f] for f in ("who", "folder", "synced", "people")}, "conflicts": conflicts,
            "lead": lead["who"], "leading": lead["copy"] == share["copy"]}
