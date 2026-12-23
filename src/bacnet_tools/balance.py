"""Pure VAV air balancing rules (domain module): design airflows, results and the flow factor correction.

The tech drives a box to its design airflow, measures it with a hood, and enters what was measured.
This judges the result and works out the corrected flow factor. No I/O, no clocks.
"""

from __future__ import annotations

import math

from .functest import CONTROLLER
from .pointlist import COMMAND_TYPES, _clean, _csv, _header_key, _key, _number, format_address, parse_table

TARGETS = {"max": "Cooling maximum", "min": "Minimum", "heat": "Heating maximum"}
ROLES = {"flow": "Airflow reading", "setpoint": "Airflow setpoint", "factor": "Flow factor"}
# How a controller uses its factor decides which way to correct it
FORMULAS = {
    "gain": "A larger factor gives more airflow (factor x signal)",
    "pressure": "A larger factor gives less airflow (pressure / factor)",
}


def clean_setup(raw: dict) -> dict:
    out: dict = {role: _clean(raw.get(role))[:200] for role in ROLES}
    out["formula"] = str(raw.get("formula") or "gain")
    if out["formula"] not in FORMULAS:
        raise ValueError("choose how the controller uses its flow factor")
    out["tolerance"] = _number(raw.get("tolerance")) if raw.get("tolerance") not in (None, "") else 10
    if out["tolerance"] is None or not 1 <= out["tolerance"] <= 50:
        raise ValueError("the tolerance must be 1 to 50 percent")
    return out


def clean_design(raw: dict) -> dict:
    """Design airflows for one box. Blank or zero means the box has no such airflow to balance."""
    out = {}
    for t, title in TARGETS.items():
        v = _number(raw.get(t))
        if v is not None and v < 0:
            raise ValueError(f"{title.lower()} airflow cannot be negative")
        out[t] = v or None
    if out["max"] and out["min"] and out["min"] > out["max"]:
        raise ValueError("minimum airflow is above the cooling maximum")
    return out


def parse_designs(text: str, controllers: list[str]) -> dict[str, dict]:
    """Read pasted lines of `controller, cooling maximum, minimum, heating maximum`. A title row is skipped."""
    known = {_key(c): c for c in controllers}
    out: dict[str, dict] = {}
    errors = []
    for n, row in enumerate(parse_table(text), start=1):
        name, *values = [*row, "", "", "", ""][:4]
        if not _clean(name) or (n == 1 and _header_key(name) in ("controller", "name", "box", "unit", "vav", "equipment", "tag")):
            continue
        if _key(name) not in known:
            errors.append(f"line {n}: {_clean(name)} is not in the points list")
            continue
        try:
            out[known[_key(name)]] = clean_design(dict(zip(TARGETS, values)))
        except ValueError as exc:
            errors.append(f"line {n} ({_clean(name)}): {exc}")
    if errors:
        raise ValueError("; ".join(errors[:5]) + (f"; and {len(errors) - 5} more" if len(errors) > 5 else ""))
    if not out:
        raise ValueError("enter at least one controller and its airflows")
    return out


def find_points(setup: dict, controller: str, points: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """The points to use on one box: `(points by role, problems)`. Roles left blank in the setup are skipped."""
    own = {_key(p["name"]): p for p in points}
    found, problems = {}, []
    for role, title in ROLES.items():
        name = setup[role].replace(CONTROLLER, controller)
        point = own.get(_key(name))
        if not name:
            continue
        if point is None:
            problems.append(f"no point named {name}")
        elif not format_address(point):
            problems.append(f"{name} has no BACnet address")
        elif role == "setpoint" and point["obj_type"] not in COMMAND_TYPES:
            problems.append(f"{name} is {format_address(point)}, so it cannot be the {title.lower()}")
        else:
            found[role] = point
    return found, problems


def show_flow(value: float | None) -> float | None:
    """An airflow without the digits that mean nothing. Small ones, such as m3/s, keep four figures."""
    return value if value is None else round(value, 1) if abs(value) >= 1000 else float(f"{value:.4g}")


def judge(design: float, measured: float, reading: float | None, tolerance: float) -> dict:
    """The measured airflow must be near design, and the controller must agree with what was measured."""
    percent = measured / design * 100
    notes = []
    if abs(percent - 100) > tolerance + 1e-9:
        notes.append(f"measured {measured:g} is {percent:.0f}% of design {design:g}")
    if reading is not None and abs(reading - measured) > measured * tolerance / 100 + 1e-9:
        notes.append(f"the controller reads {reading:.4g} but {measured:g} was measured")
    return {"percent": round(percent, 1), "outcome": "fail" if notes else "pass", "detail": "; ".join(notes)}


def corrected_factor(formula: str, factor: float | None, reading: float | None, measured: float) -> float | None:
    """The factor that would make the controller read what was measured, or None if it is near enough or there is not enough to go on."""
    if not factor or not reading or factor < 0 or reading < 0 or measured <= 0:
        return None
    ratio = measured / reading
    if abs(ratio - 1) < 0.02:  # closer than a hood can measure
        return None
    return float(f"{factor * ratio if formula == 'gain' else factor / ratio ** 2:.4g}")


def make_result(setup: dict, design: dict, raw: dict) -> dict:
    """Check what the tech entered and work out the result."""
    target = str(raw.get("target"))
    if target not in TARGETS:
        raise ValueError("choose which airflow was measured")
    if not design.get(target):
        raise ValueError(f"there is no design airflow for {TARGETS[target].lower()}")
    values = {k: _number(raw.get(k)) for k in ("measured", "reading", "factor")}
    if values["measured"] is None or values["measured"] < 0:
        raise ValueError("enter the airflow you measured")
    return {
        "target": target, "design": design[target], "tolerance": setup["tolerance"], **values,
        **judge(design[target], values["measured"], values["reading"], setup["tolerance"]),
        "new_factor": corrected_factor(setup["formula"], values["factor"], values["reading"], values["measured"]),
        "note": str(raw.get("note") or "").strip()[:1000],
    }


def flow_rows(controllers: list[str], designs: dict[str, dict], results: list[dict]) -> list[dict]:
    """Every design airflow with its first and latest result. Changing the design means it has to be measured again."""
    own: dict[tuple, list[dict]] = {}
    for r in results:
        own.setdefault((r["controller"], r["target"]), []).append(r)
    rows = []
    for name in controllers:
        for target in TARGETS:
            design = (designs.get(name) or {}).get(target)
            if not design:
                continue
            got = own.get((name, target), [])
            last = got[-1] if got else None
            status = "untested" if last is None else "retest" if last["design"] != design else last["outcome"]
            rows.append({"controller": name, "target": target, "design": design, "status": status,
                         "first": got[0] if got else None, "last": last, "times": len(got)})
    return rows


def balance_csv(rows: list[dict]) -> str:
    out = [["Controller", "Airflow", "Design", "Status", "As found", "Final measured", "Percent of design", "Controller reading",
            "Flow factor", "Measured by", "Measured at", "Note", "Times measured"]]
    for r in rows:
        first, last = r["first"] or {}, r["last"] or {}
        out.append([r["controller"], TARGETS[r["target"]], r["design"], r["status"].upper(), first.get("measured"), last.get("measured"),
                    last.get("percent"), last.get("reading"), last.get("factor"), last.get("initials"), last.get("ts"),
                    last.get("note"), r["times"]])
    return _csv(out)


def clean_hold(raw: dict) -> dict:
    """A group command: one value for the same point on many controllers, for a limited time."""
    point = _clean(raw.get("point"))
    value, minutes = _number(raw.get("value")), _number(raw.get("minutes"))
    if not point:
        raise ValueError("choose a point")
    if value is None or not math.isfinite(value):
        raise ValueError("enter a value to send")
    if minutes is None or not 1 <= minutes <= 480:
        raise ValueError("release after 1 to 480 minutes")
    return {"point": point, "value": value, "minutes": minutes}
