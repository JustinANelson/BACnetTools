"""Tests VAV dampers and reheat valves by moving them and watching the box respond (I/O adapter around vavtest.py).

A few boxes run at once, each in its own thread. Whatever happens to a box - a failed check, Stop,
a lost controller, the server closing - its valve and damper are released before the result is saved.
"""

from __future__ import annotations

import copy
import datetime
import threading
import time
from typing import Callable

from .functest_runner import PointWork, Stopped
from .job_store import Job
from .vavtest import (
    at_percent,
    basis,
    closed_problems,
    judge_damper,
    judge_reheat,
    open_problems,
    seen,
    setpoint_problems,
    setpoint_skip,
    to_percent,
)

POLL_S = 3.0
SETTLE_S = 15.0  # airflow lags behind the damper
STEADY_S = 60.0  # how long the discharge air must hold still before the valve is opened


class VavTester(PointWork):
    """One batch of boxes at a time. `ops` is the JobApi, which does the guarded reads and writes."""

    def __init__(self, ops) -> None:
        self.ops = ops
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._queue: list[dict] = []
        self._state: dict = {"job": "", "total": 0, "boxes": {}, "error": ""}

    # --- Called from requests ---

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, job: Job, settings: dict, targets: list[dict], initials: str) -> None:
        """Test each of `targets`, which hold `controller`, `where`, `points` by role, `parts` and `design`."""
        with self._lock:
            if self.running():
                raise ValueError("VAV tests are already running")
            self._stop.clear()
            self._queue = list(targets)
            self._state = {"job": job.path.stem, "total": len(targets), "boxes": {}, "error": ""}
            self._thread = threading.Thread(target=self._run_all, args=(job, settings, initials), daemon=True)
            self._thread.start()

    def stop(self, wait: float = 0) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    def status(self) -> dict:
        now = time.monotonic()
        with self._lock:
            out = copy.deepcopy(self._state)
            out["running"] = self.running()
        out["stopping"] = out["running"] and self._stop.is_set()
        out["finished"] = sum(b["done"] for b in out["boxes"].values())
        for b in out["boxes"].values():
            end = b.pop("until")
            b["left"] = max(0, round(end - now)) if end is not None else None
        return out

    # --- Threads ---

    def _run_all(self, job: Job, settings: dict, initials: str) -> None:
        workers = [threading.Thread(target=self._work, args=(job, settings, initials), daemon=True)
                   for _ in range(min(settings["at_once"], len(self._queue)))]
        for w in workers:
            w.start()
        for w in workers:
            w.join()

    def _next(self) -> dict | None:
        with self._lock:
            if self._stop.is_set() or self._state["error"] or not self._queue:
                return None
            t = self._queue.pop(0)
            self._state["boxes"][t["controller"]] = {"phase": "Getting ready", "until": None, "done": False, "stuck": False}
            return t

    def _show(self, t: dict, phase: str, seconds: float | None = None, **more) -> None:
        with self._lock:
            self._state["boxes"][t["controller"]].update(
                phase=phase, until=None if seconds is None else time.monotonic() + seconds, **more)

    def _fail_batch(self, text: str) -> None:
        """Start no more boxes. Those already running finish, so they are released properly."""
        with self._lock:
            self._state["error"] = self._state["error"] or text

    def _work(self, job: Job, settings: dict, initials: str) -> None:
        while (t := self._next()) is not None:
            started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            results, stuck = self._test_box(t, settings)
            for r in results:
                r.update(controller=t["controller"], initials=initials, ts=started, settings=settings)
            try:
                job.add_vav_results(results)
            except Exception as exc:  # the tech must hear about this, and the rest must not go on unrecorded
                self._fail_batch(f"the results on {t['controller']} could not be saved: {exc}")
            if stuck:  # someone has to look at this controller before any more are commanded
                self._fail_batch(f"{t['controller']} is still overridden: {', '.join(stuck)}")
            self._show(t, "Finished", done=True, stuck=bool(stuck))

    def _test_box(self, t: dict, s: dict) -> tuple[list[dict], list[str]]:
        points, where, results = t["points"], t["where"], []
        moved = [points[r] for r in ("damper", "reheat") if r in points]
        ready, outcome, trouble = False, "", ""
        readings: dict = {}
        try:
            for p in moved:
                self._check_free(p, where)
            for role in ("position", "flow", "flow_sp", "discharge"):
                if role in points:
                    self._reading(points[role], where)  # a faulted or out-of-service point proves nothing
            ready = True
            if "reheat" in points:  # no heat while the damper is closed
                self._command(t, "reheat", 0)
            for part in t["parts"]:
                readings = {}
                found = (self._damper if part == "damper" else self._reheat)(t, s, readings)
                results.append({"part": part, "outcome": "fail" if found else "pass", "detail": "; ".join(found), "readings": readings})
        except Stopped:
            outcome, trouble = "stopped", "stopped by the tech"
        except Exception as exc:
            outcome, trouble = "error", str(exc) or type(exc).__name__
        for part in t["parts"][len(results):]:
            results.append({"part": part, "outcome": outcome, "detail": trouble, "readings": readings})
            readings = {}
        # Nothing was commanded unless the points were free to begin with, so what is ours now came from this test
        self._show(t, "Releasing")
        stuck = self._release_all(moved, where) if ready else []
        for r in results:
            r["seen"], r["basis"] = seen(r["part"], r["readings"], points), basis(r["part"], points)
            if stuck:
                r["outcome"], r["detail"] = "error", f"Still overridden: {', '.join(stuck)}. {r['detail']}".strip()
        return results, stuck

    def _command(self, t: dict, role: str, percent: float) -> None:
        if self._stop.is_set():
            raise Stopped
        res = self.ops.command_point(t["points"][role], t["where"], at_percent(t["points"][role], percent))
        if res["warning"]:
            raise ValueError(f"{t['points'][role]['name']}: {res['warning']}")

    def _watch(self, t: dict, phase: str, seconds: float, roles: tuple[str, ...], done: Callable[[dict, float], bool]) -> tuple[dict, float, bool]:
        """Read `roles` until `done(values, elapsed)` or the time is up. Returns the last values, the time taken and if it was done."""
        self._show(t, phase, seconds)
        points = {r: t["points"][r] for r in roles if r in t["points"]}
        began = time.monotonic()
        while True:
            values = {}
            got = self.ops.read_box(points, t["where"])
            trouble = got.get("error", "")
            for role, v in got.get("values", {}).items():
                if v["fault"] or v["value"] is None:
                    trouble = f"{points[role]['name']} {'is in fault' if v['fault'] else 'gave no reading'}"
                values[role] = v["value"]
            took = time.monotonic() - began
            if not trouble and done(values, took):
                return values, took, True
            if took >= seconds:
                if trouble:  # one lost reply is let go, but the last reading has to be good
                    raise ValueError(trouble)
                return values, took, False
            if self._stop.wait(min(POLL_S, seconds - took)):
                raise Stopped

    def _damper(self, t: dict, s: dict, r: dict) -> list[str]:
        points, design = t["points"], t["design"]

        def position(v):
            return to_percent(points["position"], v["position"]) if "position" in v else None

        def travel(when: str, percent: float, problems: Callable[[dict], list[str]], certain: bool) -> None:
            self._command(t, "damper", percent)
            # Without a position or an airflow to aim for, only the full travel time shows it has arrived
            values, took, _ok = self._watch(
                t, f"Damper {'opening' if percent else 'closing'}", s["stroke"], ("position", "flow"),
                lambda v, elapsed: certain and elapsed >= SETTLE_S and not problems(v))
            r.update({f"{when}_position": position(values), f"{when}_flow": values.get("flow"), f"{when}_seconds": round(took, 1)})

        travel("open", 100, lambda v: open_problems(s, position(v), v.get("flow"), design),
               "position" in points or bool(design and s["min_flow"]))
        travel("closed", 0, lambda v: closed_problems(s, position(v), v.get("flow"), r["open_flow"]),
               "position" in points or bool(r["open_flow"]))
        r["auto_skipped"] = setpoint_skip(points) or ("" if r["open_flow"] else "there is no airflow")
        if not r["auto_skipped"]:
            self._follow_setpoint(t, s, r)
        return judge_damper(s, r, design)

    def _follow_setpoint(self, t: dict, s: dict, r: dict) -> None:
        """Give the damper back and see if the controller brings the airflow to its own setpoint."""
        self.ops.release_point(t["points"]["damper"], t["where"])
        since: list[float] = []  # when the airflow came to the setpoint, so that passing through it does not count

        def holding(v: dict, elapsed: float) -> bool:
            if setpoint_problems(s, v["flow"], v["flow_sp"], r["open_flow"]):
                since.clear()
            else:
                since.append(elapsed)
            return bool(since) and elapsed - since[0] >= SETTLE_S

        values, _took, _ok = self._watch(t, "In automatic, finding its airflow setpoint", s["track_minutes"] * 60, ("flow", "flow_sp"), holding)
        r.update(auto_flow=values["flow"], auto_setpoint=values["flow_sp"])

    def _reheat(self, t: dict, s: dict, r: dict) -> list[str]:
        self._command(t, "damper", s["heat_damper"])
        limit, roles, recent = s["minutes"] * 60, ("discharge", "flow"), []

        def air(v: dict) -> bool:
            return v.get("flow") is None or v["flow"] > 0

        def steady(v: dict, elapsed: float) -> bool:
            recent.append((elapsed, v["discharge"]))
            window = [x for when, x in recent if when >= elapsed - STEADY_S]
            return elapsed >= STEADY_S and air(v) and max(window) - min(window) <= s["rise"] / 10

        def hot_enough(v: dict, _elapsed: float) -> bool:
            if not air(v):
                raise ValueError("the airflow stopped, so the valve was released")
            return v["discharge"] - r["start"] >= s["rise"]

        values, _took, ok = self._watch(t, "Waiting for a steady temperature", limit, roles, steady)
        if not air(values):
            raise ValueError("no airflow, so the valve was not opened")
        if not ok:
            raise ValueError(f"the discharge air did not hold steady within {s['minutes']:g} minutes with the valve closed")
        r["start"] = values["discharge"]
        self._command(t, "reheat", 100)
        r["hot"] = self._watch(t, "Valve open, waiting for heat", limit, roles, hot_enough)[0]["discharge"]
        self._command(t, "reheat", 0)
        if r["hot"] - r["start"] >= s["rise"]:  # otherwise there is no heat to lose
            r["end"] = self._watch(t, "Valve closed, waiting to cool", limit, roles,
                                   lambda v, _elapsed: v["discharge"] - r["start"] <= s["within"])[0]["discharge"]
        return judge_reheat(s, r)

