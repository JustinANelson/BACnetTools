"""Pure rules for automatic VAV damper and reheat valve tests: limits, what each box can be tested for, and judging.

Domain module: no I/O, no clocks. vav_runner.py moves the dampers and valves and takes the readings.
"""

from __future__ import annotations

from .pointlist import _csv, _number, format_address, unit_key

PARTS = {"damper": "Damper test", "reheat": "Reheat valve test"}
# setting -> (title, lowest, highest, default)
LIMITS = {
    "at_once": ("Boxes tested at once", 1, 20, 4),
    "stroke": ("Longest damper travel (seconds)", 10, 900, 180),
    "tolerance": ("Damper position tolerance (%)", 1, 50, 10),
    "min_flow": ("Lowest airflow when open (% of design maximum, 0 to skip)", 0, 200, 90),
    "leak": ("Most airflow when closed (% of airflow when open)", 0, 100, 10),
    "track": ("Airflow in automatic, within (% of its setpoint)", 1, 50, 10),
    "track_minutes": ("Longest wait to reach the airflow setpoint (minutes)", 1, 60, 5),
    "heat_damper": ("Damper position for the valve test (%)", 10, 100, 50),
    "minutes": ("Longest wait for each temperature change (minutes)", 1, 60, 10),
    "rise": ("Least discharge air rise (degrees)", 1, 100, 10),
    "within": ("After closing, back to within (degrees)", 0.5, 50, 5),
}
_CELSIUS = {"rise": 5, "within": 2.5}
_POINTS = {"damper": ("damper", "position", "flow", "flow_sp"), "reheat": ("damper", "reheat", "discharge", "flow")}


def uses_celsius(boxes: list[dict]) -> bool:
    units = [unit_key(b["points"]["discharge"].get("units")) for b in boxes if "discharge" in b["points"]]
    return units.count(unit_key("degC")) * 2 > len(units)


def clean_settings(raw: dict, *, celsius: bool = False) -> dict:
    out: dict = {part: bool(raw.get(part, True)) for part in PARTS}
    for key, (title, low, high, default) in LIMITS.items():
        given = raw.get(key)
        value = _number(given) if given not in (None, "") else _CELSIUS.get(key, default) if celsius else default
        if value is None or not low <= value <= high:
            raise ValueError(f"{title.split(' (')[0].lower()} must be {low:g} to {high:g}")
        out[key] = value
    out["at_once"] = int(out["at_once"])
    return out


def ends(point: dict) -> tuple[float, float]:
    """The closed and open values of a damper or valve: 0 and 1, the range in the points list, or 0 and 100."""
    if point["obj_type"] in ("BO", "BV", "BI"):
        return 0.0, 1.0
    low, high = point.get("min"), point.get("max")
    return (float(low), float(high)) if low is not None and high is not None and high > low else (0.0, 100.0)


def at_percent(point: dict, percent: float) -> float:
    """The value to command. A two-position damper or valve can only be opened or closed."""
    low, high = ends(point)
    if point["obj_type"] in ("BO", "BV"):
        return high if percent > 0 else low
    return low + (high - low) * percent / 100


def to_percent(point: dict, value: float) -> float:
    low, high = ends(point)
    return (value - low) / (high - low) * 100


def problem(part: str, points: dict[str, dict]) -> str:
    """Why a box cannot have this test, or blank if it can."""
    if part == "reheat" and "reheat" not in points:
        return "no reheat valve point"
    if "damper" not in points:
        return "no damper command point"
    if part == "damper" and "position" not in points and "flow" not in points:
        return "no damper position or airflow point"
    if part == "reheat" and "discharge" not in points:
        return "no discharge air temp point"
    moved = [points[r] for r in ("damper", "reheat") if r in points and (part == "reheat" or r == "damper")]
    stepped = next((p for p in moved if p["obj_type"] in ("MSO", "MSV")), None)
    return f"{stepped['name']} is multi-state, so it has no open and closed value" if stepped else ""


def basis(part: str, points: dict[str, dict]) -> str:
    """What a result depends on. If an address or range changes, the test has to be run again."""
    return "; ".join(f"{r}={format_address(points[r])},{points[r].get('min')},{points[r].get('max')}" for r in _POINTS[part] if r in points)


# --- Judging ----------------------------------------------------------------

def open_problems(s: dict, position: float | None, flow: float | None, design: float | None) -> list[str]:
    out = []
    if position is not None and position < 100 - s["tolerance"]:
        out.append(f"commanded open, but the position is {position:.0f}%")
    if flow is not None and flow <= 0:
        out.append("no airflow with the damper open")
    elif flow is not None and design and flow < design * s["min_flow"] / 100:
        out.append(f"airflow with the damper open is {flow:g}, {flow / design * 100:.0f}% of design {design:g}")
    return out


def closed_problems(s: dict, position: float | None, flow: float | None, open_flow: float | None) -> list[str]:
    out = []
    if position is not None and position > s["tolerance"]:
        out.append(f"commanded closed, but the position is {position:.0f}%")
    if flow is not None and open_flow is not None and open_flow > 0 and flow > open_flow * s["leak"] / 100:
        out.append(f"airflow with the damper closed is {flow:g}, {flow / open_flow * 100:.0f}% of the airflow when open")
    return out


def setpoint_skip(points: dict[str, dict]) -> str:
    """Why the airflow cannot be compared with its setpoint, or blank if it can."""
    if "flow" not in points or "flow_sp" not in points:
        return "no airflow setpoint point" if "flow" in points else "no airflow point"
    flow, target = (unit_key(points[r].get("units")) for r in ("flow", "flow_sp"))
    return f"airflow is in {points['flow']['units']} but its setpoint is in {points['flow_sp']['units']}" if flow and target and flow != target else ""


def setpoint_problems(s: dict, flow: float, target: float, open_flow: float) -> list[str]:
    """In automatic, the damper has to hold the airflow the controller is asking for."""
    allowed = max(target * s["track"] / 100, open_flow * 0.02)  # a tiny setpoint cannot be held to a few percent
    if target <= 0:
        allowed = open_flow * s["leak"] / 100
    return [f"in automatic the airflow is {flow:g}, but its setpoint is {target:g}"] if abs(flow - max(target, 0)) > allowed else []


def judge_damper(s: dict, r: dict, design: float | None) -> list[str]:
    """Everything wrong with a damper, from readings taken with it open, closed and back in automatic."""
    found = open_problems(s, r["open_position"], r["open_flow"], design) + closed_problems(
        s, r["closed_position"], r["closed_flow"], r["open_flow"])
    backwards = [closed > opened for opened, closed in (
        (r["open_position"], r["closed_position"]), (r["open_flow"], r["closed_flow"])) if opened is not None and closed is not None]
    if found and backwards and all(backwards):
        found.insert(0, "the damper moves the wrong way")
    if r.get("auto_flow") is not None:
        found += setpoint_problems(s, r["auto_flow"], r["auto_setpoint"], r["open_flow"])
    return found


def judge_reheat(s: dict, r: dict) -> list[str]:
    """Everything wrong with a valve, from the discharge air before, with it open, and after closing it."""
    rise = r["hot"] - r["start"]
    if rise <= -s["rise"] / 2:
        return [f"discharge air fell from {r['start']:g} to {r['hot']:g} with the valve open, so it may work backwards"]
    if rise < s["rise"]:
        return [f"discharge air only went from {r['start']:g} to {r['hot']:g} with the valve open"]
    if r["end"] - r["start"] > s["within"]:
        return [f"discharge air was still {r['end']:g} after the valve closed, {r['end'] - r['start']:.3g} above where it started"]
    return []


def seen(part: str, r: dict, points: dict[str, dict]) -> str:
    """The readings in words, for the page and the report."""
    def unit(role):
        u = (points.get(role) or {}).get("units")
        return f" {u}" if u else ""

    if part == "damper":
        def at(when, word):
            shown = [f"{r[f'{when}_position']:.0f}%" if r.get(f"{when}_position") is not None else "",
                     f"{r[f'{when}_flow']:g}{unit('flow')}" if r.get(f"{when}_flow") is not None else ""]
            return f"{word} {', '.join(x for x in shown if x)} after {r[f'{when}_seconds']:.0f} s" if f"{when}_seconds" in r else ""
        texts = [at("open", "Open:"), at("closed", "Closed:")]
        if r.get("auto_flow") is not None:
            texts.append(f"In automatic: {r['auto_flow']:g}{unit('flow')}, setpoint {r['auto_setpoint']:g}{unit('flow_sp')}")
        elif r.get("auto_skipped"):
            texts.append(f"Setpoint not checked: {r['auto_skipped']}")
    else:
        texts = [f"{word} {r[k]:g}{unit('discharge')}" for k, word in (("start", "Valve closed:"), ("hot", "Open:"), ("end", "Closed again:")) if k in r]
    return ". ".join(t for t in texts if t)


# --- Results ----------------------------------------------------------------

def vav_rows(boxes: list[dict], results: list[dict]) -> list[dict]:
    """Each test on each box with its latest result. `boxes` come from boxes.box_rows."""
    last = {(r["controller"], r["part"]): r for r in results}
    rows = []
    for b in boxes:
        if not {"damper", "reheat"} & b["points"].keys():
            continue  # something other than a VAV box that shares a column
        for part in PARTS:
            why, got = problem(part, b["points"]), last.get((b["name"], part))
            status = "untested" if got is None else "retest" if got["basis"] != basis(part, b["points"]) else got["outcome"]
            rows.append({"controller": b["name"], "part": part, "problem": why, "status": status, "last": got})
    return rows


def counted(rows: list[dict]) -> list[dict]:
    """The rows that belong in the report. Until one of these tests is run, the job is not expected to have any."""
    return [r for r in rows if r["last"] or not r["problem"]] if any(r["last"] for r in rows) else []


def vav_csv(rows: list[dict]) -> str:
    out = [["Controller", "Test", "Status", "Detail", "Readings", "Tested by", "Tested at"]]
    for r in rows:
        last = r["last"] or {}
        out.append([r["controller"], PARTS[r["part"]], "NOT POSSIBLE" if r["problem"] and not last else r["status"].upper(),
                    last.get("detail") or (r["problem"] if not last else ""), last.get("seen"), last.get("initials"), last.get("ts")])
    return _csv(out)
