"""Commissioning checklist execution adapter (I/O boundary around checklist.py)."""

from __future__ import annotations

import time
from typing import Callable

from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import read_property, write_property
from .checklist import evaluate_assertion, summarize_results
from .device import OBJECT_TYPE_BY_NAME, PROP_PRESENT_VALUE


def _obj_type(val: object) -> int:
    if isinstance(val, int):
        return val
    s = str(val).strip().lower()
    if s.isdigit():
        return int(s)
    if s in OBJECT_TYPE_BY_NAME:
        return OBJECT_TYPE_BY_NAME[s]
    raise ValueError(f"unknown object type: {val}")


def run_checklist(
    plan: dict,
    *,
    read_fn: Callable[..., dict] | None = None,
    write_fn: Callable[..., dict] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> dict:
    """Execute a declarative commissioning checklist plan."""
    do_read = read_fn or read_property
    do_write = write_fn or write_property
    do_sleep = sleep_fn or time.sleep

    target_ip = str(plan.get("target_ip") or "")
    port = int(plan.get("port") or DEFAULT_BIP_PORT)
    dnet = int(plan["dnet"]) if plan.get("dnet") not in (None, "") else None
    dadr = bytes.fromhex(str(plan.get("dadr") or "").replace(":", "").replace("-", "")) if plan.get("dadr") else b""

    saved: dict[str, object] = {}
    results: list[dict] = []

    for step in plan.get("steps", []):
        name = str(step.get("name") or step.get("action") or "step")
        action = str(step.get("action") or "").lower()
        ip = str(step.get("target_ip") or target_ip)
        sp = int(step.get("port") or port)
        try:
            if action == "wait":
                secs = float(step.get("seconds", 1.0))
                do_sleep(secs)
                results.append({"name": name, "action": action, "passed": True, "detail": f"waited {secs}s"})
            elif action == "read":
                ot = _obj_type(step["obj_type"])
                res = do_read(ip, ot, int(step["instance"]), int(step.get("prop_id", PROP_PRESENT_VALUE)), target_port=sp, dnet=dnet, dadr=dadr)
                ok = bool(res.get("ok"))
                val = res.get("value")
                if ok and step.get("save_as"):
                    saved[str(step["save_as"])] = val
                results.append({"name": name, "action": action, "passed": ok, "detail": f"value={val}" if ok else str(res.get("error"))})
            elif action == "write":
                ot = _obj_type(step["obj_type"])
                res = do_write(
                    ip, ot, int(step["instance"]), step["value"],
                    prop_id=int(step.get("prop_id", PROP_PRESENT_VALUE)),
                    value_type=step.get("value_type"),
                    priority=int(step.get("priority", 8)) if step.get("priority") is not None else None,
                    target_port=sp, dnet=dnet, dadr=dadr,
                )
                ok = bool(res.get("ok"))
                results.append({"name": name, "action": action, "passed": ok, "detail": f"wrote {step['value']}" if ok else str(res.get("error"))})
            elif action == "release":
                ot = _obj_type(step["obj_type"])
                prio = int(step.get("priority", 8))
                res = do_write(
                    ip, ot, int(step["instance"]), 0,
                    prop_id=int(step.get("prop_id", PROP_PRESENT_VALUE)),
                    value_type="null",
                    priority=prio,
                    target_port=sp, dnet=dnet, dadr=dadr,
                )
                ok = bool(res.get("ok"))
                results.append({"name": name, "action": action, "passed": ok, "detail": f"released prio {prio}" if ok else str(res.get("error"))})
            elif action in ("assert_range", "assert_eq", "assert_ne", "assert_delta"):
                ot = _obj_type(step["obj_type"])
                res = do_read(ip, ot, int(step["instance"]), int(step.get("prop_id", PROP_PRESENT_VALUE)), target_port=sp, dnet=dnet, dadr=dadr)
                if not res.get("ok"):
                    results.append({"name": name, "action": action, "passed": False, "detail": f"read failed: {res.get('error')}"})
                else:
                    baseline = saved.get(str(step.get("baseline"))) if step.get("baseline") else None
                    ev = evaluate_assertion(step, res.get("value"), baseline=baseline)
                    results.append({"name": name, "action": action, "passed": ev["passed"], "detail": ev["detail"]})
            else:
                results.append({"name": name, "action": action, "passed": False, "detail": f"unknown action: {action}"})
        except Exception as exc:
            results.append({"name": name, "action": action, "passed": False, "detail": f"error: {exc}"})

    return summarize_results(str(plan.get("name") or "Commissioning Checklist"), results)
