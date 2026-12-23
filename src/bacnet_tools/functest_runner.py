"""Runs functional tests in the background, one controller at a time (I/O adapter around functest.py).

Whatever happens in a run - a failed check, Stop, a lost controller, the server closing -
every point it commanded is released before the run is recorded.
"""

from __future__ import annotations

import copy
import datetime
import threading
import time

from .functest import basis, describe_step, evaluate, overall, resolve
from .job_store import Job
from .pointlist import format_address

POLL_S = 2.0
ASK_LIMIT_S = 1800  # points stay commanded while a question waits, so it cannot wait forever
RELEASE_TRIES = 3


class Stopped(Exception):
    pass


class CheckFailed(Exception):
    pass


class PointWork:
    """Careful point handling shared by everything that tests a controller. `self.ops` is the JobApi."""

    def _check_free(self, point: dict, where: dict) -> None:
        obj = self.ops.inspect_point(point, where)
        if obj["priority_array"] is None:
            raise ValueError(f"{point['name']} has no priority array, so a command could not be released")
        if obj["priority_8"] is not None:
            raise ValueError(f"{point['name']} is already overridden at priority 8. Release it before testing")

    def _reading(self, point: dict, where: dict) -> float:
        """A live value that can be trusted: a faulted or out-of-service point proves nothing."""
        obj = self.ops.inspect_point(point, where)
        if (obj.get("status_flags") or {}).get("fault"):
            raise ValueError(f"{point['name']} is in fault")
        if obj.get("out_of_service"):
            raise ValueError(f"{point['name']} is out of service, so its value is not live")
        value = obj["present_value"]
        if not isinstance(value, (int, float)):
            raise ValueError(f"{point['name']} read {value!r}, which is not a number")
        return float(f"{float(value):.7g}")

    def _release_all(self, commanded: list[dict], where: dict) -> list[str]:
        """Release in reverse order. Returns the points that could not be released."""
        stuck = []
        for p in reversed(commanded):
            for attempt in range(RELEASE_TRIES):
                try:
                    if self.ops.has_override(p, where):
                        self.ops.release_point(p, where)
                    break
                except Exception:
                    if attempt < RELEASE_TRIES - 1:
                        time.sleep(0.5)
            else:
                stuck.append(f"{p['name']} ({format_address(p)})")
        return stuck


class TestRunner(PointWork):
    """One queue of runs at a time. `ops` is the JobApi, which does the guarded reads and writes."""

    __test__ = False  # not a unittest case

    def __init__(self, ops) -> None:
        self.ops = ops
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._answered = threading.Event()
        self._answer: dict = {}
        self._thread: threading.Thread | None = None
        self._state: dict = {"running": False}
        self._deadline: float | None = None

    # --- Called from requests ---

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, job: Job, test: dict, targets: list[dict], initials: str) -> None:
        """Run `test` on each of `targets`, which hold `controller`, `points` and `where`."""
        with self._lock:
            if self.running():
                raise ValueError(f"{self._state['name']} is already running on {self._state['controller']}")
            self._stop.clear()
            self._answered.clear()
            self._deadline = None
            self._state = {
                "running": True, "stopping": False, "job": job.path.stem, "test": test["id"], "name": test["name"],
                "controller": targets[0]["controller"], "total": len(targets), "finished": [], "steps": [], "current": 0,
                "ask": None, "error": "",
            }
            self._thread = threading.Thread(target=self._run_all, args=(job, test, targets, initials), daemon=True)
            self._thread.start()

    def stop(self, wait: float = 0) -> None:
        self._update(stopping=self.running())
        self._stop.set()
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(wait)

    def answer(self, ask_id: int, ok: bool, note: str) -> None:
        with self._lock:
            ask = self._state.get("ask")
            if not ask or ask["id"] != ask_id:
                raise ValueError("that question is no longer waiting for an answer")
            self._answer = {"ok": ok, "note": note}
            self._state["ask"] = None
        self._answered.set()

    def status(self) -> dict:
        with self._lock:
            out = copy.deepcopy(self._state)
            out["running"] = self.running()
            out["left"] = max(0, round(self._deadline - time.monotonic())) if self._deadline is not None else None
        return out

    # --- Run thread ---

    def _update(self, **values) -> None:
        with self._lock:
            self._state.update(values)

    def _run_all(self, job: Job, test: dict, targets: list[dict], initials: str) -> None:
        for t in targets:
            if self._stop.is_set():
                break
            steps = [{"text": describe_step(s, t["controller"]), "outcome": "", "detail": ""} for s in test["steps"]]
            self._update(controller=t["controller"], steps=steps, current=0, ask=None)
            started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            run = self._run_one(test, t)
            run.update(ts=started, test_id=test["id"], name=test["name"], controller=t["controller"], initials=initials)
            try:
                run["id"] = job.add_run(run)
            except Exception as exc:  # the tech must hear about this, and a queue must not go on unrecorded
                self._update(error=f"the result on {t['controller']} could not be saved: {exc}")
                break
            with self._lock:
                self._state["finished"].append({k: run[k] for k in ("id", "controller", "outcome", "detail", "unreleased")})
            if run["unreleased"]:
                break  # someone has to look at this controller before any more are commanded

    def _run_one(self, test: dict, t: dict) -> dict:
        found, problems = resolve(test, t["controller"], t["points"])
        done: list[dict] = []
        detail = "; ".join(problems)
        commanded = list({p["id"]: p for s in test["steps"] if s["action"] == "set" and (p := found.get(s["point"]))}.values())
        baselines: dict[str, float] = {}
        ready = False
        try:
            if problems:
                raise ValueError(detail)
            for p in commanded:
                self._check_free(p, t["where"])
            ready = True
            for i, step in enumerate(test["steps"]):
                self._update(current=i)
                outcome, note = "pass", ""
                try:
                    if self._stop.is_set():
                        raise Stopped
                    note = self._step(step, found.get(step.get("point")), t, baselines)
                except Stopped:
                    outcome, note = "stopped", "stopped by the tech"
                except CheckFailed as exc:
                    outcome, note = "fail", str(exc)
                except Exception as exc:
                    outcome, note = "error", str(exc) or type(exc).__name__
                finally:
                    self._deadline = None
                record = {"text": describe_step(step, t["controller"]), "outcome": outcome, "detail": note}
                done.append(record)
                with self._lock:
                    self._state["steps"][i] = record
                    self._state["ask"] = None
                if outcome in ("stopped", "error") or (outcome == "fail" and not test["keep_going"]):
                    break
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            done.append({"text": "Get ready", "outcome": "error", "detail": detail})
        # Nothing was commanded unless the points were free to begin with, so what is ours now came from this run
        unreleased = self._release_all(commanded, t["where"]) if ready else []
        first_bad = next((s for s in done if s["outcome"] != "pass"), None)
        outcome = overall(done)
        detail = ""
        if first_bad:
            detail = f"{first_bad['text']}{' ' if first_bad['text'].endswith('?') else ': '}{first_bad['detail']}"
        if unreleased:
            outcome = "error"
            detail = f"Still overridden: {', '.join(unreleased)}. {detail}".strip()
        return {"outcome": outcome, "detail": detail, "steps": done, "unreleased": unreleased, "basis": basis(test, found)}

    def _step(self, step: dict, point: dict | None, t: dict, baselines: dict[str, float]) -> str:
        where, action = t["where"], step["action"]
        if action == "set":
            res = self.ops.command_point(point, where, step["value"])
            if res["warning"]:
                raise ValueError(res["warning"])
            return f"now {self._show(res['object'])}"
        if action == "release":
            if self.ops.has_override(point, where):
                self.ops.release_point(point, where)
            return "in automatic control"
        if action == "wait":
            self._sleep(step["seconds"])
            return ""
        if action == "record":
            value = self._reading(point, where)
            baselines[point["id"]] = value
            return f"read {value:g}"
        if action == "ask":
            return self._ask(step["question"])
        return self._check(step, point, where, baselines.get(point["id"]))

    @staticmethod
    def _show(obj: dict) -> str:
        value = obj["present_value"]
        return f"{value:g}" if isinstance(value, float) else str(value)

    def _sleep(self, seconds: float) -> None:
        self._deadline = time.monotonic() + seconds
        if self._stop.wait(seconds):
            raise Stopped

    def _check(self, step: dict, point: dict, where: dict, baseline: float | None) -> str:
        end = time.monotonic() + step["within"]
        self._deadline = end if step["within"] else None
        while True:
            ok, seen, problem = False, "", None
            try:
                ok, seen = evaluate(step, self._reading(point, where), baseline)
            except Exception as exc:  # one lost reply should not fail a ten-minute check
                problem = exc
            if ok:
                return seen
            left = end - time.monotonic()
            if left <= 0:
                if problem is not None:
                    raise problem
                raise CheckFailed(seen)
            if self._stop.wait(min(POLL_S, left)):
                raise Stopped

    def _ask(self, question: str) -> str:
        self._answered.clear()
        self._deadline = time.monotonic() + ASK_LIMIT_S
        self._update(ask={"id": time.monotonic_ns(), "question": question})
        while not self._answered.wait(0.1):
            if self._stop.is_set():
                raise Stopped
            if time.monotonic() > self._deadline:
                raise ValueError(f"nobody answered within {ASK_LIMIT_S // 60} minutes")
        note = self._answer["note"]
        if not self._answer["ok"]:
            raise CheckFailed(note or "the tech answered no")
        return note or "yes"
