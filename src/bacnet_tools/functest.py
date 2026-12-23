"""Pure functional-test rules: steps by point name, checks, and when a result goes stale.

Domain module: no I/O, no clocks, no randomness.

A test names points rather than addresses, so one test runs on every controller that
has those points. `{controller}` in a point name stands for the controller's own name.
"""

from __future__ import annotations

import json
import math

from .pointlist import COMMAND_TYPES, _clean, _csv, _key, _number, format_address, unit_key

MAX_STEPS = 100
MAX_SECONDS = 3600
CONTROLLER = "{controller}"

# action -> title shown in the editor
ACTIONS = {
    "set": "Command a point",
    "release": "Release a point",
    "wait": "Wait",
    "record": "Record a reading",
    "check": "Check a point",
    "ask": "Ask the tech",
}
# check -> (title, how many numbers it takes)
CHECKS = {
    "between": ("is between", 2),
    "at_least": ("is at least", 1),
    "at_most": ("is at most", 1),
    "equals": ("equals", 1),
    "rises": ("rises by at least", 1),
    "falls": ("falls by at least", 1),
}
OUTCOMES = ("pass", "fail", "stopped", "error")


def _seconds(text: object, what: str, *, allow_zero: bool) -> float:
    try:
        v = _number(text)
    except ValueError:
        v = None
    if v is None and allow_zero and not _clean(text):
        return 0
    if v is None or not (0 if allow_zero else 1) <= v <= MAX_SECONDS:
        raise ValueError(f"{what} must be a number of seconds up to {MAX_SECONDS}")
    return v


def _required(text: object, what: str) -> float:
    try:
        v = _number(text)
    except ValueError:
        v = None
    if v is None:
        raise ValueError(f"enter {what}")
    return v


def clean_step(raw: dict) -> dict:
    """Validate one step and keep only the fields its action uses."""
    action = str(raw.get("action") or "")
    if action not in ACTIONS:
        raise ValueError("choose what the step does")
    if action == "wait":
        return {"action": action, "seconds": _seconds(raw.get("seconds"), "the wait", allow_zero=False)}
    if action == "ask":
        question = _clean(raw.get("question"))
        if not question:
            raise ValueError("enter a question")
        return {"action": action, "question": question[:300]}
    point = _clean(raw.get("point"))
    if not point:
        raise ValueError("choose a point")
    step = {"action": action, "point": point}
    if action == "set":
        step["value"] = _required(raw.get("value"), "a value to command")
    elif action == "check":
        op = str(raw.get("op") or "")
        if op not in CHECKS:
            raise ValueError("choose what to check")
        step["op"] = op
        step["value"] = _required(raw.get("value"), "a value to check against")
        if CHECKS[op][1] == 2:
            step["high"] = _required(raw.get("high"), "both ends of the range")
            if step["value"] > step["high"]:
                raise ValueError("the low end of the range is above the high end")
        if op in ("rises", "falls") and step["value"] <= 0:
            raise ValueError("the change must be more than zero")
        step["within"] = _seconds(raw.get("within"), "the time allowed", allow_zero=True)
    return step


def clean_test(raw: dict) -> dict:
    """Validate a whole test. Errors name the step, so the editor can show them as they are."""
    name = _clean(raw.get("name"))
    if not name:
        raise ValueError("enter a test name")
    steps, recorded = [], set()
    for n, item in enumerate(raw.get("steps") or [], start=1):
        try:
            step = clean_step(item)
            if step["action"] == "record":
                recorded.add(_key(step["point"]))
            elif step.get("op") in ("rises", "falls") and _key(step["point"]) not in recorded:
                raise ValueError(f"add a step before this one that records {step['point']}, so there is something to compare with")
        except ValueError as exc:
            raise ValueError(f"step {n}: {exc}") from None
        steps.append(step)
    if not steps:
        raise ValueError("add at least one step")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"a test can have up to {MAX_STEPS} steps")
    if not any(s["action"] in ("check", "ask") for s in steps):
        raise ValueError("add at least one check or question, or the test could never fail")
    return {"name": name[:80], "purpose": _clean(raw.get("purpose"))[:500], "keep_going": bool(raw.get("keep_going")), "steps": steps}


def _secs(v: float) -> str:
    return f"{v:g} s" if v < 120 else f"{v / 60:g} min"


def describe_step(step: dict, controller: str = "") -> str:
    """The step as one plain sentence."""
    point = step.get("point", "")
    if controller:
        point = point.replace(CONTROLLER, controller)
    action = step["action"]
    if action == "set":
        return f"Command {point} to {step['value']:g}"
    if action == "release":
        return f"Release {point}"
    if action == "wait":
        return f"Wait {_secs(step['seconds'])}"
    if action == "record":
        return f"Record {point}"
    if action == "ask":
        return step["question"]
    text = f"Check that {point} {CHECKS[step['op']][0]} {step['value']:g}"
    if step["op"] == "between":
        text += f" and {step['high']:g}"
    return text + (f" within {_secs(step['within'])}" if step["within"] else "")


def resolve(test: dict, controller: str, points: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """Find the test's points on one controller: `(points by step name, problems)`."""
    own = {_key(p["name"]): p for p in points}
    found: dict[str, dict] = {}
    problems: list[str] = []
    for step in test["steps"]:
        ref = step.get("point")
        if not ref:
            continue
        name = ref.replace(CONTROLLER, controller)
        point = own.get(_key(name))
        if point is None:
            problem = f"no point named {name}"
        elif not format_address(point):
            problem = f"{name} has no BACnet address"
        elif step["action"] in ("set", "release") and point["obj_type"] not in COMMAND_TYPES:
            problem = f"{name} is {format_address(point)}, which cannot be commanded"
        else:
            found[ref] = point
            continue
        if problem not in problems:
            problems.append(problem)
    return found, problems


def basis(test: dict, found: dict[str, dict]) -> str:
    """What a result proves. If this changes, the test has to be run again."""
    return json.dumps([
        test["steps"],
        sorted([ref, format_address(p), unit_key(p.get("units")), p.get("device_instance")] for ref, p in found.items()),
    ], sort_keys=True)


def run_status(run: dict | None, current_basis: str) -> str:
    if run is None:
        return "untested"
    return "retest" if run["basis"] != current_basis else run["outcome"]


def evaluate(step: dict, value: object, baseline: float | None = None) -> tuple[bool, str]:
    """Judge a reading: `(ok, what was seen)`."""
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return False, f"read {value!r}, which is not a number"
    v, target, op = float(f"{value:.7g}"), step["value"], step["op"]
    if op in ("rises", "falls"):
        if baseline is None:
            return False, "nothing was recorded to compare with"
        change = v - baseline
        ok = change >= target - 1e-6 if op == "rises" else -change >= target - 1e-6
        moved = "did not change" if abs(change) < 1e-9 else f"{'rose' if change > 0 else 'fell'} by {abs(change):.6g}"
        return ok, f"{moved}, from {baseline:g} to {v:g}"
    slack = 1e-6 * max(1.0, abs(target))  # controllers send 32-bit reals
    ok = {
        "between": target - slack <= v <= step.get("high", target) + slack,
        "at_least": v >= target - slack,
        "at_most": v <= target + slack,
        "equals": abs(v - target) <= slack,
    }[op]
    return ok, f"read {v:g}"


def overall(steps: list[dict]) -> str:
    """Outcome of a run from its finished steps."""
    for outcome in ("error", "stopped", "fail"):
        if any(s["outcome"] == outcome for s in steps):
            return outcome
    return "pass"


def tests_csv(rows: list[dict]) -> str:
    """Current status of every test on every controller it applies to."""
    out = [["Test", "Controller", "Status", "Run by", "Run at", "Detail"]]
    out += [[r["test"], r["controller"], r["status"].upper(), r.get("initials"), r.get("ts"), r.get("detail")] for r in rows]
    return _csv(out)


def runs_csv(runs: list[dict]) -> str:
    """Every step of every run ever made."""
    out = [["Run", "Started at", "Test", "Controller", "Run result", "Run by", "Step", "What", "Step result", "Detail"]]
    for r in runs:
        for n, s in enumerate(r["steps"], start=1):
            out.append([r["id"], r["ts"], r["name"], r["controller"], r["outcome"].upper(), r["initials"], n,
                        s["text"], s["outcome"].upper(), s["detail"]])
    return _csv(out)


def starter_tests() -> list[dict]:
    """Examples that use the point names in the blank points list. Meant to be edited."""
    def cmd(point, value):
        return {"action": "set", "point": point, "value": value}

    def check(point, op, value, within=0, high=None):
        step = {"action": "check", "point": point, "op": op, "value": value, "within": within}
        return {**step, "high": high} if high is not None else step

    return [
        {"name": "Damper stroke", "purpose": "The damper follows its command and airflow responds.", "keep_going": False, "steps": [
            cmd("Damper Command", 0), check("Airflow", "at_most", 100, 180), {"action": "record", "point": "Airflow"},
            cmd("Damper Command", 100), check("Airflow", "rises", 200, 180),
            {"action": "ask", "question": "Did the damper move fully closed, then fully open?"},
        ]},
        {"name": "Reheat valve", "purpose": "Opening the valve heats the supply air, and closing it stops the heat.", "keep_going": False, "steps": [
            cmd("Heating Valve", 0), {"action": "wait", "seconds": 120}, {"action": "record", "point": "Discharge Air Temp"},
            cmd("Heating Valve", 100), check("Discharge Air Temp", "rises", 10, 600), {"action": "record", "point": "Discharge Air Temp"},
            cmd("Heating Valve", 0), check("Discharge Air Temp", "falls", 5, 600),
        ]},
    ]
