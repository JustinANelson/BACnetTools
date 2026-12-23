"""Pure commissioning report for a job: what is outstanding, sign-off, and one printable HTML page.

Domain module: no I/O, no clocks. The page needs no other files, so it can be saved, emailed or printed to PDF.
"""

from __future__ import annotations

import hashlib
import json

from .balance import TARGETS
from .html_report import _esc
from .issues import STATUSES
from .startup import OUTCOMES, device_notes
from .trend import trend_html
from .vavtest import PARTS

DETAILS = {
    "project_number": "Project number", "address": "Site address", "client": "Client",
    "company": "Prepared by (company)", "prepared_by": "Prepared by (name)",
}
SECTIONS = {
    "startup": "Startup", "devices": "Controllers",
    "issues": "Issues", "checkout": "Point checkout", "balance": "Air balancing", "vav": "VAV damper and reheat valve tests", "tests": "Functional tests", "steps": "Every step of each test",
    "snapshots": "Before and after comparison", "trends": "Trends",
}
STATUS_WORDS = {
    "untested": "To do", "pass": "Pass", "fail": "Fail", "na": "N/A", "retest": "Retest", "stopped": "Stopped", "error": "Not finished",
}
_PILL = {"pass": "ok", "closed": "ok", "fail": "bad", "error": "bad", "open": "bad", "retest": "warn", "stopped": "warn", "fixed": "warn"}


def clean_details(raw: dict) -> dict:
    """What the tech filled in and chose for the report."""
    def number(value):
        return int(value) if value not in (None, "") else None

    out: dict = {f: " ".join(str(raw.get(f) or "").split())[:200] for f in DETAILS}
    out["notes"] = str(raw.get("notes") or "").strip()[:5000]
    sections = raw.get("sections")
    out["sections"] = [s for s in SECTIONS if s in sections] if sections is not None else [s for s in SECTIONS if s != "steps"]
    out["before"], out["after"] = number(raw.get("before")), number(raw.get("after"))
    out["trends"] = [int(t) for t in raw.get("trends") or []]
    return out


def clean_signoff(raw: dict) -> dict:
    out = {f: " ".join(str(raw.get(f) or "").split())[:120] for f in ("name", "role", "company")}
    if not out["name"]:
        raise ValueError("enter the name of the person signing off")
    return {**out, "note": str(raw.get("note") or "").strip()[:1000]}


def test_rows(tests: list[dict]) -> list[tuple[dict, dict]]:
    """Every test paired with each controller it fits or has been run on."""
    return [(t, c) for t in tests for c in t["controllers"] if c["last"] or not c["problems"]]


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def summary(points: list[dict], tests: list[dict], issues: list[dict], overridden: int = 0, startup: list[dict] = (), flows: list[dict] = (),
            vav: list[dict] = ()) -> dict:
    """Counts, and everything that stands between the job and being finished.

    `overridden` is how many of the job's points this program still holds at priority 8, and
    `startup` has every checklist item for every unit. `flows` has every design airflow,
    and `vav` every damper and reheat valve test.
    """
    def count(rows, *statuses):
        return sum(r["status"] in statuses for r in rows)

    runs = [c for _t, c in test_rows(tests)]
    is_open = [i for i in issues if i["status"] != "closed"]
    marked = [(c["mark"] or {}).get("outcome", "") for c in startup]
    problems, not_done = marked.count("fail"), marked.count("")
    outstanding = [text for n, text in (
        (overridden, f"{_plural(overridden, 'point')} still overridden by BACnetTools"),
        (problems, f"{_plural(problems, 'startup item')} with a problem"),
        (not_done, f"{_plural(not_done, 'startup item')} not done"),
        (count(points, "fail"), f"{_plural(count(points, 'fail'), 'point')} failed"),
        (count(points, "retest"), f"{_plural(count(points, 'retest'), 'point')} to retest"),
        (count(points, "untested"), f"{_plural(count(points, 'untested'), 'point')} not checked"),
        (count(runs, "fail", "error", "stopped"), f"{_plural(count(runs, 'fail', 'error', 'stopped'), 'functional test')} not passed"),
        (count(runs, "retest"), f"{_plural(count(runs, 'retest'), 'functional test')} to retest"),
        (count(runs, "untested"), f"{_plural(count(runs, 'untested'), 'functional test')} not run"),
        (count(flows, "fail"), f"{_plural(count(flows, 'fail'), 'airflow')} outside the tolerance"),
        (count(flows, "retest"), f"{_plural(count(flows, 'retest'), 'airflow')} to measure again"),
        (count(flows, "untested"), f"{_plural(count(flows, 'untested'), 'airflow')} not measured"),
        (count(vav, "fail", "error", "stopped"), f"{_plural(count(vav, 'fail', 'error', 'stopped'), 'VAV test')} not passed"),
        (count(vav, "retest"), f"{_plural(count(vav, 'retest'), 'VAV test')} to retest"),
        (count(vav, "untested"), f"{_plural(count(vav, 'untested'), 'VAV test')} not run"),
        (len(is_open), f"{_plural(len(is_open), 'issue')} not closed"),
    ) if n]
    return {
        "points": len(points), "points_done": count(points, "pass", "na"), "tests": len(runs), "tests_done": count(runs, "pass", "na"),
        "issues": len(issues), "issues_open": len(is_open), "outstanding": outstanding,
        "startup": len(marked), "startup_done": len(marked) - problems - not_done,
        "flows": len(flows), "flows_done": count(flows, "pass"),
        "vav": len(vav), "vav_done": count(vav, "pass", "na"),
    }


def fingerprint(points: list[dict], tests: list[dict], issues: list[dict], startup: list[dict] = (), flows: list[dict] = (),
                vav: list[dict] = ()) -> str:
    """Changes whenever a result, test, issue, startup item, airflow or VAV test does, so a sign-off can say what it covered."""
    state = [
        [[p["id"], p["address"], p["status"], (p["last"] or {}).get("id")] for p in points],
        [[t["id"], t["text"], c["name"], c["status"], (c["last"] or {}).get("id")] for t, c in test_rows(tests)],
        [[i["id"], i["title"], i["status"], len(i["log"])] for i in issues],
        [[c["checklist"]["id"], c["item"]["text"], c["unit"]["name"], (c["mark"] or {}).get("id")] for c in startup],
        [[f["controller"], f["target"], f["design"], (f["last"] or {}).get("id")] for f in flows],
        [[v["controller"], v["part"], v["status"], (v["last"] or {}).get("id")] for v in vav],
    ]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()[:16]


# --- The page ---------------------------------------------------------------

def _when(ts: str | None) -> str:
    return (ts or "")[:16].replace("T", " ")


def _value(v: object) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    return f"{v:.7g}" if isinstance(v, float) else str(v)


def _pill(status: str, words: dict) -> str:
    return f'<span class="pill {_PILL.get(status, "")}">{_esc(words[status])}</span>'


class _Html(str):
    """Text that is already HTML, so the table does not escape it."""


def _table(heads: list[str], rows: list[list], cls: str = "") -> str:
    def cell(v):
        return v if isinstance(v, _Html) else _esc(_value(v))

    body = "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows)
    head = "".join(f"<th>{_esc(h)}</th>" for h in heads)
    return f'<div class="wide"><table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _issues(issues: list[dict]) -> str:
    if not issues:
        return "<p>No issues were raised.</p>"
    rows = []
    for i in sorted(issues, key=lambda i: (i["status"] == "closed", i["id"])):
        log = "".join(
            f"<div>{_esc(_when(e['ts']))} {_esc(e['initials'])}: {_esc(e['note'] or STATUSES[e['status']])}</div>" for e in i["log"])
        rows.append([i["id"], _Html(_pill(i["status"], STATUSES)), i["controller"], i["title"], i["assigned"], _Html(log)])
    return _table(["No.", "Status", "Controller", "Issue", "Assigned to", "History"], rows, "issues")


def _startup(cells: list[dict]) -> str:
    """One grid for each checklist, then what was written about any item."""
    out = []
    short = {"pass": "Done", "fail": "Problem", "na": "N/A", "": ""}
    by_checklist: dict[int, list[dict]] = {}
    for c in cells:
        by_checklist.setdefault(c["checklist"]["id"], []).append(c)
    for own in by_checklist.values():
        checklist, grid, notes = own[0]["checklist"], {}, []
        for c in own:
            mark = c["mark"] or {"outcome": ""}
            grid.setdefault(c["unit"]["name"], (c["unit"], []))[1].append(mark)
            if mark.get("note") or mark["outcome"] == "fail":
                notes.append([c["unit"]["name"], c["item"]["text"], _Html(_pill(mark["outcome"], OUTCOMES)), mark["initials"], _when(mark["ts"]), mark["note"]])
        rows = []
        for unit, marks in grid.values():
            last = max((m for m in marks if m["outcome"]), key=lambda m: m["id"], default={})
            rows.append([unit["name"], unit["type"], unit["location"], *(short[m["outcome"]] for m in marks),
                         " ".join(x for x in (last.get("initials"), _when(last.get("ts"))) if x)])
        out.append(f"<h3>{_esc(checklist['name'])}</h3><ol>" + "".join(f"<li>{_esc(i['text'])}</li>" for i in checklist["items"]) + "</ol>")
        out.append(_table(["Equipment", "Type", "Location", *(str(n) for n in range(1, len(checklist["items"]) + 1)), "Last marked"], rows))
        if notes:
            out.append("<h4>Notes and problems</h4>" + _table(["Equipment", "Item", "Status", "By", "Marked", "Note"], notes))
    return "".join(out)


def _devices(units: list[dict]) -> str:
    rows = [[u["name"], d["instance"], d.get("vendor"), d.get("model"), d.get("firmware"), d.get("application"),
             d.get("status") if d["online"] else "did not answer", _when(d["ts"])] for u in units if (d := u["device"])]
    if not rows:
        return ""
    notes = "".join(f"<li>{_esc(n)}</li>" for n in device_notes(units))
    return _table(["Controller", "Device", "Vendor", "Model", "Firmware", "Application", "Status", "Checked"], rows) + (f"<ul>{notes}</ul>" if notes else "")


def _checkout(points: list[dict]) -> str:
    out = []
    by_controller: dict[str, list[dict]] = {}
    for p in points:
        by_controller.setdefault(p["controller"], []).append(p)
    for name, own in by_controller.items():
        done = sum(p["status"] in ("pass", "na") for p in own)
        rows = []
        for p in own:
            r = p["last"] or {}
            note = "; ".join(x for x in (r.get("note"), f"Retest: {p['retest']}" if p.get("retest") else "") if x)
            rows.append([p["name"], p["address"], _Html(_pill(p["status"], STATUS_WORDS)), r.get("value"), r.get("measured"),
                         r.get("commanded"), p.get("units"), r.get("initials"), _when(r.get("ts")), note])
        out.append(f"<h3>{_esc(name)} <small>{done} of {len(own)} done</small></h3>" + _table(
            ["Point", "Address", "Result", "Live", "Measured", "Commanded", "Units", "By", "Checked", "Note"], rows))
    return "".join(out) or "<p>There are no points in the list.</p>"


def _balance(flows: list[dict]) -> str:
    rows = []
    for f in flows:
        first, last = f["first"] or {}, f["last"] or {}
        percent = f"{last['percent']:g}%" if last else ""
        rows.append([f["controller"], TARGETS[f["target"]], f["design"], _Html(_pill(f["status"], STATUS_WORDS)), first.get("measured"),
                     last.get("measured"), percent, last.get("reading"), last.get("factor"), last.get("initials"), _when(last.get("ts")), last.get("note")])
    return _table(["Controller", "Airflow", "Design", "Result", "As found", "Final", "Of design", "Controller reads", "Flow factor", "By", "Measured", "Note"], rows) if rows else ""


def _vav(vav: list[dict]) -> str:
    rows = []
    for v in vav:
        last = v["last"] or {}
        rows.append([v["controller"], PARTS[v["part"]], _Html(_pill(v["status"], STATUS_WORDS)), last.get("detail"), last.get("seen"),
                     last.get("initials"), _when(last.get("ts"))])
    return _table(["Controller", "Test", "Result", "Detail", "Readings", "By", "Tested"], rows) if rows else ""


def _tests(tests: list[dict], runs: dict[int, dict], with_steps: bool) -> str:
    out = []
    for t in tests:
        rows, steps = [], []
        for _t, c in test_rows([t]):
            last = c["last"] or {}
            rows.append([c["name"], _Html(_pill(c["status"], STATUS_WORDS)), last.get("initials"), _when(last.get("ts")), last.get("detail")])
            run = runs.get(last.get("id")) if with_steps else None
            if run:
                steps.append(f"<h4>{_esc(c['name'])}, {_esc(_when(run['ts']))}</h4>" + _table(
                    ["Step", "What", "Result", "Detail"],
                    [[n, s["text"], _Html(_pill(s["outcome"], STATUS_WORDS)), s["detail"]] for n, s in enumerate(run["steps"], 1)]))
        out.append(f"<h3>{_esc(t['name'])}</h3>" + (f"<p>{_esc(t['purpose'])}</p>" if t["purpose"] else ""))
        if not with_steps:
            out.append("<ol>" + "".join(f"<li>{_esc(s)}</li>" for s in t["text"]) + "</ol>")
        out.append(_table(["Controller", "Result", "Run by", "Run at", "Detail"], rows) if rows else "<p>No controller has the points for this test.</p>")
        out += steps
    return "".join(out) or "<p>There are no functional tests.</p>"


def _comparison(compare: dict) -> str:
    before, after = compare["before"], compare["after"]
    out = [f"<p>{_esc(before['label'])} ({_esc(_when(before['ts']))}) compared with {_esc(after['label'])} ({_esc(_when(after['ts']))}). "
           "This lists changes to settings, setpoints and overrides. Normal changes to inputs and outputs are left out.</p>"]
    rows = [
        [c["controller"], x["name"] or x["object"], x["what"], *("none" if v in (None, "") else v for v in (x["before"], x["after"]))]
        for c in compare["controllers"] for x in c["settings"]
    ]
    problems = "".join(f"<li>{_esc(c['controller'])}: {_esc(p)}</li>" for c in compare["controllers"] for p in c["problems"])
    out.append(_table(["Controller", "Point", "What changed", "Before", "After"], rows) if rows else "<p>No settings changed.</p>")
    if problems:
        out.append(f"<p>Not fully compared:</p><ul>{problems}</ul>")
    return "".join(out)


def _trends(trends: list[tuple[dict, list[dict]]]) -> str:
    return "".join(
        f"<h3>{_esc(head['name'])}</h3><p>{_esc(_when(samples[0]['ts']) if samples else _when(head['started']))} to "
        f"{_esc(_when(samples[-1]['ts']) if samples else '')}, read every {_value(head['every'])} s</p>{trend_html(head, samples)}"
        for head, samples in trends)


def _signoffs(signoffs: list[dict], current: str) -> str:
    rows = []
    for s in signoffs:
        if s["withdrawn"]:
            continue
        covered = f"{s['summary']}. " + ("" if s["fingerprint"] == current else "The job has changed since this sign-off.")
        rows.append([s["name"], s["role"], s["company"], _when(s["ts"]), covered.strip(), s["note"]])
    recorded = _table(["Name", "Role", "Company", "Recorded", "State of the job", "Note"], rows) if rows else ""
    line = "<div><span>Name</span><span>Company</span><span>Signature</span><span>Date</span></div>"
    return recorded + f'<div class="sign">{line * 3}</div>'


def signoff_text(s: dict) -> str:
    """One line on what was done when someone signed off."""
    text = f"{s['points_done']} of {_plural(s['points'], 'point')} done"
    if s["startup"]:
        text = f"{s['startup_done']} of {_plural(s['startup'], 'startup item')} done, " + text
    if s["tests"]:
        text += f", {s['tests_done']} of {_plural(s['tests'], 'functional test')} done"
    if s["flows"]:
        text += f", {s['flows_done']} of {_plural(s['flows'], 'airflow')} balanced"
    if s["vav"]:
        text += f", {s['vav_done']} of {_plural(s['vav'], 'VAV test')} done"
    return text + (f", {_plural(s['issues_open'], 'issue')} not closed" if s["issues_open"] else "")


def render_job_report(data: dict) -> str:
    """The whole report. `data` holds the job's current state and what the tech chose to include."""
    d, s = data["details"], data["summary"]
    facts = [(title, d[f]) for f, title in DETAILS.items() if d[f]] + [("Report made", _when(data["generated"])), ("Points list", f"revision {data['revision']}")]
    tiles = [(title, f"{n} of {total}") for title, n, total in (
        ("Startup items done", s["startup_done"], s["startup"]), ("Points done", s["points_done"], s["points"]), ("Functional tests done", s["tests_done"], s["tests"]),
        ("Airflows balanced", s["flows_done"], s["flows"]), ("VAV tests done", s["vav_done"], s["vav"]),
        ("Issues not closed", s["issues_open"], s["issues"])) if total]
    body = {
        "startup": lambda: _startup(data["startup"]),
        "devices": lambda: _devices(data["units"]),
        "issues": lambda: _issues(data["issues"]),
        "checkout": lambda: _checkout(data["points"]),
        "balance": lambda: _balance(data["flows"]),
        "vav": lambda: _vav(data["vav"]),
        "tests": lambda: _tests(data["tests"], data["runs"], "steps" in d["sections"]),
        "snapshots": lambda: _comparison(data["compare"]) if data["compare"] else "",
        "trends": lambda: _trends(data["trends"]),
    }
    sections = "".join(
        f"<section><h2>{_esc(SECTIONS[name])}</h2>{html}</section>" for name, make in body.items() if name in d["sections"] and (html := make()))
    if s["outstanding"]:
        state = '<div class="box bad"><b>Still outstanding</b><ul>' + "".join(f"<li>{_esc(x)}</li>" for x in s["outstanding"]) + "</ul></div>"
    elif s["points"] or s["startup"]:
        state = '<div class="box ok"><b>Nothing outstanding</b></div>'
    else:
        state = ""
    notes = f"<section><h2>Notes</h2><p class=\"notes\">{_esc(d['notes'])}</p></section>" if d["notes"] else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Commissioning report - {_esc(data['name'])}</title>
<style>
:root{{color-scheme:light;--ink:#17202e;--mute:#5e6a7c;--line:#cfd6e1;--accent:#1565c0}}
*{{box-sizing:border-box}}
body{{margin:0;background:#fff;color:var(--ink);font:13px/1.45 system-ui,-apple-system,sans-serif}}
main{{max-width:1060px;margin:0 auto;padding:24px}}
h1{{margin:0;font-size:24px}} h2{{margin:28px 0 8px;font-size:18px;border-bottom:2px solid var(--ink);padding-bottom:4px}}
h3{{margin:18px 0 6px;font-size:14.5px}} h4{{margin:12px 0 4px;font-size:13px}} small{{font-weight:400;color:var(--mute)}}
p{{margin:6px 0}} .notes{{white-space:pre-wrap}} .muted{{color:var(--mute)}}
.top{{display:flex;justify-content:space-between;align-items:start;gap:16px}}
button{{font:inherit;padding:8px 14px;border:1px solid var(--accent);border-radius:7px;background:var(--accent);color:#fff;cursor:pointer;white-space:nowrap}}
dl{{display:grid;grid-template-columns:max-content 1fr;gap:2px 16px;margin:14px 0}} dt{{color:var(--mute)}} dd{{margin:0;overflow-wrap:anywhere}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}}
.tiles div{{border:1px solid var(--line);border-radius:8px;padding:10px 14px}} .tiles span{{display:block;color:var(--mute)}} .tiles b{{font-size:20px}}
.box{{border:1px solid;border-radius:8px;padding:10px 14px}} .box ul{{margin:4px 0 0;padding-left:20px}}
.box.ok{{color:#1b7a38;background:#e9f7ee}} .box.bad{{color:#8a5300;background:#fff4de}}
.wide{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:12px}} th,td{{text-align:left;vertical-align:top;padding:5px 7px;border-bottom:1px solid var(--line);overflow-wrap:break-word}}
th{{color:var(--mute);font-weight:600}} thead{{display:table-header-group}} tr{{break-inside:avoid}}
.issues td:nth-child(4),.issues td:nth-child(6){{min-width:200px}}
.pill{{display:inline-block;white-space:nowrap;padding:1px 8px;border:1px solid var(--line);border-radius:99px;font-weight:600}}
.pill.ok{{color:#1b7a38;border-color:#1b7a38}} .pill.bad{{color:#c62828;border-color:#c62828}} .pill.warn{{color:#8a5300;border-color:#8a5300}}
.trend{{margin:0 0 10px;break-inside:avoid}} .trend figcaption span{{color:var(--mute)}}
.trend-plot{{position:relative;padding-left:52px}} .trend-plot svg{{display:block;width:100%;height:84px;overflow:visible}}
.trend-plot>span{{position:absolute;left:0;width:46px;text-align:right;font-size:11px;color:var(--mute)}} .hi{{top:-3px}} .mid{{top:34px}} .lo{{bottom:-3px}}
.trend path{{fill:none;vector-effect:non-scaling-stroke;stroke-linecap:round;stroke-linejoin:round}}
.trend .grid{{stroke:var(--line);stroke-width:1}} .trend .line{{stroke:var(--accent);stroke-width:2}}
.trend-axis{{display:flex;justify-content:space-between;padding-left:52px;font-size:11px;color:var(--mute)}}
.sign div{{display:grid;grid-template-columns:2fr 2fr 3fr 1fr;gap:18px;margin-top:44px;break-inside:avoid}} .sign span{{border-top:1px solid var(--ink);padding-top:3px;color:var(--mute)}}
h2,h3,h4{{break-after:avoid}}
@page{{margin:14mm}}
@media print{{main{{padding:0;max-width:none}} button{{display:none}} .wide{{overflow:visible}} *{{print-color-adjust:exact;-webkit-print-color-adjust:exact}}}}
</style>
</head>
<body>
<main>
<div class="top"><div><h1>{_esc(data['name'])}</h1><p class="muted">Controls commissioning report</p></div><button type="button" onclick="print()">Print or save as PDF</button></div>
<dl>{"".join(f"<dt>{_esc(k)}</dt><dd>{_esc(v)}</dd>" for k, v in facts)}</dl>
<div class="tiles">{"".join(f"<div><span>{_esc(k)}</span><b>{_esc(v)}</b></div>" for k, v in tiles)}</div>
{state}
{notes}
{sections}
<section><h2>Sign-off</h2>{_signoffs(data["signoffs"], data["fingerprint"])}</section>
</main>
</body>
</html>
"""
