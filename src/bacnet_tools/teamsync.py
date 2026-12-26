"""Pure rules for merging one job from several computers (domain module): no I/O, no clocks.

A job is split into records, such as one result or one design airflow. Each version of a
record says which copies' changes it includes (`v`, a counter for each copy). That tells a
newer version from one made without knowing about the other. Versions made separately are
all kept until someone changes the record again, so the order of syncing does not matter.
"""

from __future__ import annotations

import json
from typing import Callable

FILE_FORMAT = 1
# Tables where each row is a record. Rows are never renumbered, so other rows can refer to them.
ROW_TABLES = ("results", "runs", "tests", "checklists", "marks", "flows", "vavtests", "signoffs", "snapshots", "trends")
# Settings kept by name, where each entry is a record
MAPS = ("controllers", "devices", "equipment", "designs", "tags")
SINGLES = ("generic", "balance_setup", "vav_settings", "report")
LIST = "list"
# Two people changing one of these separately have to choose. The rest take the later version.
_ASK = {
    "tests": "Functional test", "checklists": "Checklist", "equipment": "Equipment", "designs": "Design airflow",
    "tags": "Matched point", "one/generic": "Generic points", "one/balance_setup": "Tolerance and flow factor",
    "one/report": "Report details", LIST: "Points list",
}
_COPY_BITS = 14
COPIES = 1 << _COPY_BITS


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def new_row_id(now_ms: int, highest: int, copy: int) -> int:
    """A row number no other copy can give out. Later rows are higher, even if this computer's clock is behind."""
    return (max(now_ms, (highest >> _COPY_BITS) + 1) << _COPY_BITS) | copy


def kind_of(key: str) -> str:
    kind = key.split("/", 1)[0]
    return key if kind == "one" else kind


def known(key: str) -> bool:
    kind, _, name = key.partition("/")
    if kind in ROW_TABLES:
        return name.isascii() and name.isdigit()
    return key == LIST or (bool(name) and (kind in MAPS or kind == "issue" or (kind == "one" and name in SINGLES)))


def includes(a: dict, b: dict) -> bool:
    """Whether version `a` was made knowing everything in `b`."""
    return all(a["v"].get(copy, 0) >= n for copy, n in b["v"].items())


def merge_versions(versions: list[dict], when: Callable[[str], float]) -> list[dict]:
    """Drop versions that a newer one replaces. The latest comes first."""
    unique: dict[str, dict] = {}
    for x in sorted(versions, key=canonical):
        unique.setdefault(canonical(x["v"]), x)
    kept = [x for x in unique.values() if not any(y is not x and includes(y, x) for y in unique.values())]
    return sorted(kept, key=lambda x: (when(x["ts"]), canonical(x["v"])), reverse=True)


def next_version(versions: list[dict], copy: int, clock: int, *, by: str, ts: str) -> dict:
    """The mark for a change made here, which replaces every version seen so far."""
    seen: dict[str, int] = {}
    for x in versions:
        for c, n in x["v"].items():
            seen[c] = max(n, seen.get(c, 0))
    return {"v": {**seen, str(copy): clock}, "by": by, "ts": ts}


def resolve(key: str, versions: list[dict], when: Callable[[str], float]):
    """What a record holds now. `versions` come from `merge_versions`. None means it was removed."""
    if key.startswith("issue/") and len(versions) > 1:
        return _merge_issues([x["data"] for x in versions if x["data"] is not None], when)
    return versions[0]["data"]


def _merge_issues(issues: list[dict], when: Callable[[str], float]) -> dict | None:
    """Keep every note. The latest entry decides the status, and an open issue wins a tie."""
    if not issues:
        return None
    order = {"closed": 0, "fixed": 1, "open": 2}
    log = {canonical(e): e for i in issues for e in i["log"]}
    entries = sorted(log.values(), key=lambda e: (when(e["ts"]), order.get(e["status"], -1), canonical(e)))
    first = min(issues, key=lambda i: i["id"])
    merged = {**issues[0], "id": first["id"], "log": entries, "status": entries[-1]["status"]}
    if "no" in first:
        merged["no"] = first["no"]
    return merged


def must_choose(key: str, versions: list[dict]) -> bool:
    return kind_of(key) in _ASK and len({canonical(x["data"]) for x in versions}) > 1


def title(key: str, versions: list[dict]) -> str:
    kind, _, name = key.partition("/")
    what = _ASK.get(kind_of(key), kind)
    if kind in ROW_TABLES:
        name = next((x["data"]["data"].get("name", "") for x in versions if x["data"]), "")
    return what if kind in ("one", LIST) else f"{what}: {name}"


def describe(key: str, data, step_text: Callable[[dict], str]) -> list[str]:
    """One version of a record in plain lines, for choosing between two."""
    if data is None:
        return ["Removed"]
    kind = kind_of(key)
    if kind == LIST:
        points = [p for p in data["points"] if p.get("active", True)]
        lines = [f"Revision {data['revision']}, {len(points)} points"]
        return lines + ([f"Last change: {data['revisions'][-1]['label']}"] if data["revisions"] else [])
    if kind in ("tests", "checklists"):
        row = data["data"]
        head = row["name"] if row.get("active", True) else f"{row['name']} (taken off the job)"
        return [head, *([step_text(s) for s in row["steps"]] if kind == "tests" else [i["text"] for i in row["items"]])]
    if kind == "tags":
        return [str(data) if data else "Not used"]
    if isinstance(data, dict):
        lines = [f"{k}: {', '.join(map(str, v)) if isinstance(v, (list, tuple)) else v}" for k, v in data.items() if v not in (None, "", [])]
        return lines or ["Empty"]
    return [str(data)]


def check_file(payload: object) -> dict:
    """Refuse a shared file that this version cannot read safely."""
    if not isinstance(payload, dict) or payload.get("app") != "BACnetTools" or not isinstance(payload.get("format"), int):
        raise ValueError("is not a shared job file")
    if payload["format"] > FILE_FORMAT:
        raise ValueError("was made by a newer version of BACnetTools, so update this computer")
    records = payload.get("records")
    if not (all(isinstance(payload.get(f), str) for f in ("uid", "name", "created", "install", "who", "sent"))
            and all(isinstance(payload.get(f), int) for f in ("copy", "clock")) and 0 <= payload["copy"] < COPIES
            and isinstance(records, dict)):
        raise ValueError("is damaged")
    for key, versions in records.items():
        if not known(key) or not isinstance(versions, list) or not versions or not all(_is_version(key, x) for x in versions):
            raise ValueError(f"is damaged at {key[:60]!r}")
    return payload


def _is_version(key: str, x: object) -> bool:
    if not (isinstance(x, dict) and "data" in x and isinstance(x.get("ts"), str) and isinstance(x.get("by"), str)
            and isinstance(x.get("v"), dict) and x["v"] and all(isinstance(n, int) for n in x["v"].values())):
        return False
    data, kind = x["data"], key.split("/", 1)[0]
    if data is None:
        return True
    if kind in ROW_TABLES:
        return isinstance(data, dict) and isinstance(data.get("data"), dict)
    if kind == "issue":
        return (isinstance(data, dict) and isinstance(data.get("id"), int) and isinstance(data.get("key"), str)
                and isinstance(data.get("log"), list) and bool(data["log"]))
    if kind == LIST:
        return (isinstance(data, dict) and all(isinstance(data.get(f), list) for f in ("points", "revisions"))
                and all(isinstance(data.get(f), int) for f in ("revision", "next_id"))
                and all(isinstance(data.get(f), dict) for f in ("columns", "lead")))
    return True
