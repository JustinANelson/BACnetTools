"""Pure commissioning checklist evaluator and report renderer.

Domain module: no I/O, no clocks, no randomness.
"""

from __future__ import annotations

import html


def _csv_cell(val: object) -> str:
    s = "" if val is None else str(val)
    if any(ch in s for ch in (",", '"', "\n", "\r")):
        return '"' + s.replace('"', '""') + '"'
    return s


def evaluate_assertion(step: dict, reading: object, baseline: object = None) -> dict:
    """Evaluate a single checklist assertion against a live reading."""
    action = str(step.get("action", "")).lower()
    if action == "assert_range":
        try:
            v = float(reading)  # type: ignore[arg-type]
            lo = step.get("min")
            hi = step.get("max")
            ok = (lo is None or v >= float(lo)) and (hi is None or v <= float(hi))
            return {"passed": ok, "detail": f"value={v} expected in [{lo}, {hi}]"}
        except (TypeError, ValueError):
            return {"passed": False, "detail": f"non-numeric reading: {reading!r}"}
    if action == "assert_eq":
        exp = step.get("expected")
        tol = float(step.get("tol", 0.0))
        if isinstance(exp, (int, float)) and not isinstance(exp, bool):
            try:
                ok = abs(float(reading) - float(exp)) <= tol  # type: ignore[arg-type]
                return {"passed": ok, "detail": f"value={reading} expected={exp} (tol={tol})"}
            except (TypeError, ValueError):
                return {"passed": False, "detail": f"non-numeric reading: {reading!r}"}
        ok = str(reading) == str(exp)
        return {"passed": ok, "detail": f"value={reading!r} expected={exp!r}"}
    if action == "assert_ne":
        exp = step.get("expected")
        ok = str(reading) != str(exp)
        return {"passed": ok, "detail": f"value={reading!r} expected != {exp!r}"}
    if action == "assert_delta":
        try:
            v = float(reading)  # type: ignore[arg-type]
            base = float(baseline)  # type: ignore[arg-type]
            delta = v - base
            min_d = step.get("min_delta")
            max_d = step.get("max_delta")
            ok = (min_d is None or delta >= float(min_d)) and (max_d is None or delta <= float(max_d))
            return {"passed": ok, "detail": f"delta={delta:.3f} (from {base} to {v})"}
        except (TypeError, ValueError):
            return {"passed": False, "detail": f"cannot compute delta from {baseline!r} to {reading!r}"}
    return {"passed": False, "detail": f"unknown assertion: {action}"}


def summarize_results(name: str, step_results: list[dict]) -> dict:
    total = len(step_results)
    passed = sum(1 for r in step_results if r.get("passed"))
    failed = total - passed
    return {
        "name": name,
        "total": total,
        "passed": passed,
        "failed": failed,
        "ok": failed == 0,
        "steps": step_results,
    }


def render_checklist_csv(report: dict) -> str:
    lines = ["index,name,action,passed,detail"]
    for idx, s in enumerate(report.get("steps", []), start=1):
        lines.append(",".join([
            str(idx),
            _csv_cell(s.get("name", "")),
            _csv_cell(s.get("action", "")),
            "PASS" if s.get("passed") else "FAIL",
            _csv_cell(s.get("detail", "")),
        ]))
    return "\n".join(lines) + "\n"


def render_checklist_html(report: dict) -> str:
    badge = "PASS" if report.get("ok") else "FAIL"
    badge_bg = "#17653a" if report.get("ok") else "#b3141b"
    rows = []
    for idx, s in enumerate(report.get("steps", []), start=1):
        ok = bool(s.get("passed"))
        color = "#17653a" if ok else "#b3141b"
        status = "PASS" if ok else "FAIL"
        rows.append(
            f"<tr><td>{idx}</td><td>{html.escape(str(s.get('name', '')))}</td>"
            f"<td><code>{html.escape(str(s.get('action', '')))}</code></td>"
            f"<td style='color:{color};font-weight:700'>{status}</td>"
            f"<td>{html.escape(str(s.get('detail', '')))}</td></tr>"
        )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{html.escape(str(report.get('name', 'Checklist')))}</title>"
        "<style>body{font-family:Bahnschrift,'DIN Alternate',Roboto,'Segoe UI',system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#1b1e1c}"
        "table{width:100%;border-collapse:collapse;margin-top:1rem}th,td{border:1px solid #c6cac3;padding:8px 10px;text-align:left}"
        "th{background:#eceeea}.badge{display:inline-block;padding:2px 10px;border-radius:2px;color:#fff;font-weight:700}</style>"
        "</head><body>"
        f"<h1>{html.escape(str(report.get('name', 'Commissioning Checklist')))} "
        f"<span class='badge' style='background:{badge_bg}'>{badge}</span></h1>"
        f"<p>Passed: <b>{report.get('passed', 0)}</b> / {report.get('total', 0)} "
        f"(Failed: <b>{report.get('failed', 0)}</b>)</p>"
        "<table><thead><tr><th>#</th><th>Step</th><th>Action</th><th>Result</th><th>Detail</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></body></html>"
    )


def sample_checklist() -> dict:
    """Return a sample VAV damper checkout checklist plan."""
    return {
        "name": "VAV-01 Damper Checkout",
        "target_ip": "192.168.10.21",
        "port": 47808,
        "steps": [
            {"name": "Read baseline airflow", "action": "read", "obj_type": "ai", "instance": 1, "save_as": "base_cfm"},
            {"name": "Command damper closed (0%)", "action": "write", "obj_type": "av", "instance": 1, "value": 0.0, "priority": 8},
            {"name": "Wait for damper travel", "action": "wait", "seconds": 5},
            {"name": "Verify airflow dropped", "action": "assert_range", "obj_type": "ai", "instance": 1, "min": 0, "max": 100},
            {"name": "Command damper open (100%)", "action": "write", "obj_type": "av", "instance": 1, "value": 100.0, "priority": 8},
            {"name": "Wait for damper open", "action": "wait", "seconds": 5},
            {"name": "Verify airflow rose", "action": "assert_delta", "obj_type": "ai", "instance": 1, "baseline": "base_cfm", "min_delta": 50},
            {"name": "Release damper override", "action": "release", "obj_type": "av", "instance": 1, "priority": 8},
        ],
    }
