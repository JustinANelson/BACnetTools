"""Holds one point at a value on many controllers for a limited time, then releases them all (I/O adapter).

It ends when the time is up, when the tech stops it, or when the program closes. Every point it
commanded is released each time. It never replaces an override that was already there.
"""

from __future__ import annotations

import copy
import threading
import time

RELEASE_TRIES = 3
RETRY_S = 0.5


class GroupHold:
    """One group command at a time. `ops` is the JobApi, which does the guarded writes."""

    def __init__(self, ops) -> None:
        self.ops = ops
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict = {}
        self._end: float | None = None

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, job: str, hold: dict, targets: list[dict]) -> None:
        """Command `hold` on each of `targets`, which hold `point` and `where`."""
        with self._lock:
            if self.running():
                raise ValueError("a group command is already running. Stop it before starting another")
            self._stop.clear()
            self._end = None
            self._state = {**hold, "job": job, "total": len(targets), "phase": "commanding", "held": [], "skipped": [], "unreleased": []}
            self._thread = threading.Thread(target=self._run, args=(hold, targets), daemon=True)
            self._thread.start()

    def stop(self, wait: float = 0) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    def status(self) -> dict:
        with self._lock:
            left = max(0, round(self._end - time.monotonic())) if self._end is not None else None
            return {**copy.deepcopy(self._state), "running": self.running(), "stopping": self.running() and self._stop.is_set(), "left": left}

    def _add(self, field: str, item) -> None:
        with self._lock:
            self._state[field].append(item)

    def _run(self, hold: dict, targets: list[dict]) -> None:
        touched = []
        try:
            for t in targets:
                if self._stop.is_set():
                    break
                self._command(t, hold["value"], touched)
            if any(self.ops.has_override(t["point"], t["where"]) for t in touched):  # else every box refused
                with self._lock:
                    self._state["phase"] = "holding"
                    self._end = time.monotonic() + hold["minutes"] * 60
                self._stop.wait(hold["minutes"] * 60)
        finally:
            with self._lock:
                self._state["phase"] = "releasing"
                self._end = None
            for t in reversed(touched):
                self._release(t)
            with self._lock:
                self._state["phase"] = "done"

    def _command(self, t: dict, value: float, touched: list[dict]) -> None:
        point, where = t["point"], t["where"]
        try:
            obj = self.ops.inspect_point(point, where)
            if obj["priority_array"] is not None and obj["priority_8"] is not None:
                raise ValueError("already overridden at priority 8, so it was left alone")
            touched.append(t)  # from here a lost reply may still have commanded it
            res = self.ops.command_point(point, where, value)
            self._add("held", point["controller"])
            if res["warning"]:
                self._add("skipped", {"controller": point["controller"], "detail": res["warning"]})
        except Exception as exc:  # one box that is off must not stop the others
            self._add("skipped", {"controller": point["controller"], "detail": str(exc) or type(exc).__name__})

    def _release(self, t: dict) -> None:
        for attempt in range(RELEASE_TRIES):
            try:
                if self.ops.has_override(t["point"], t["where"]):
                    self.ops.release_point(t["point"], t["where"])
                return
            except Exception:
                if attempt < RELEASE_TRIES - 1:
                    time.sleep(RETRY_S)
        self._add("unreleased", t["point"]["controller"])
