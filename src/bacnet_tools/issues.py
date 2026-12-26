"""Pure issues-list rules (domain module): no I/O, no clocks.

A failed point or test raises an issue by itself, and passing it closes that issue.
Issues can also be written by hand. Every change is kept in the issue's log.
"""

from __future__ import annotations

from .pointlist import _csv

STATUSES = {"open": "Open", "fixed": "Ready to recheck", "closed": "Closed"}


def number(issue: dict) -> str:
    """What to call an issue. In a shared job it starts with the initials of the tech who raised it."""
    return issue.get("no") or str(issue["id"])


def _line(value: object, limit: int) -> str:
    return " ".join(str("" if value is None else value).split())[:limit]


def _entry(status: str, note: str, initials: str, ts: str) -> dict:
    return {"ts": ts, "initials": initials, "status": status, "note": note}


def change_issue(issue: dict | None, given: dict, initials: str, ts: str) -> dict:
    """Write a new issue, or change one. Fields that are not given stay as they are."""
    initials = _line(initials, 8)
    if not initials:
        raise ValueError("enter your initials")
    old = issue or {"title": "", "controller": "", "assigned": "", "status": "open", "key": "", "log": []}
    new = {**old, **{f: _line(given[f], n) for f, n in (("title", 200), ("controller", 100), ("assigned", 80)) if f in given}}
    new["status"] = str(given.get("status") or old["status"])
    note = str(given.get("note") or "").strip()[:1000]
    if not new["title"]:
        raise ValueError("say what the issue is")
    if new["status"] not in STATUSES:
        raise ValueError("choose open, ready to recheck or closed")
    if new["status"] == "closed" and old["status"] != "closed" and not note:
        raise ValueError("add a note saying why it can be closed")
    if issue is None or note or new["status"] != old["status"]:
        new["log"] = [*old["log"], _entry(new["status"], note, initials, ts)]
    return new


def follow_outcome(
    issue: dict | None, *, key: str, controller: str, what: str, outcome: str, note: str, initials: str, ts: str,
) -> dict | None:
    """What a new result does to the issue for that point or test. None means nothing changes."""
    if outcome == "fail":
        title = _line(f"{what}: {note}" if note else what, 200)
        if issue is None:
            return {"title": title, "controller": controller, "assigned": "", "status": "open", "key": key,
                    "log": [_entry("open", note or "Failed", initials, ts)]}
        if issue["status"] == "closed":
            issue = {**issue, "title": title}
        again = f"Failed again: {note}" if note else "Failed again"
        return {**issue, "status": "open", "log": [*issue["log"], _entry("open", again, initials, ts)]}
    if outcome in ("pass", "na") and issue is not None and issue["status"] != "closed":
        done = "Passed" if outcome == "pass" else "Marked not applicable"
        return {**issue, "status": "closed", "log": [*issue["log"], _entry("closed", f"{done}. {note}" if note else done, initials, ts)]}
    return None


def issues_csv(issues: list[dict]) -> str:
    rows = [["Issue", "Status", "Controller", "What", "Assigned to", "Raised by", "Raised at", "Last change", "History"]]
    for i in issues:
        first, last = i["log"][0], i["log"][-1]
        rows.append([number(i), STATUSES[i["status"]], i["controller"], i["title"], i["assigned"], first["initials"], first["ts"],
                     last["ts"], "\n".join(f"{e['ts'][:16].replace('T', ' ')} {e['initials']}: {e['note'] or STATUSES[e['status']]}" for e in i["log"])])
    return _csv(rows)
