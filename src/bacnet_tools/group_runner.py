"""Holds points on many controllers for a limited time, then releases them (I/O adapter).

Several points can be held together, such as dampers and heating valves, each with its own time.
Commanding a held point again changes its value without releasing it in between. Everything is
released when its time is up, when the tech releases it, or when the program closes. An override
that was already there is never replaced.
"""

from __future__ import annotations

import threading
import time

RELEASE_TRIES = 3
RETRY_S = 0.5


class GroupHold:
    """One background thread that does all group commands in turn. `ops` is the JobApi, which does the guarded writes."""

    def __init__(self, ops) -> None:
        self.ops = ops
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._alive = False
        self._job = ""
        self._queue: list[dict] = []
        self._items: dict[str, dict] = {}  # point id -> what is held
        self._problems: dict[tuple[str, str], dict] = {}
        self._busy: dict | None = None

    # --- Called from requests ---

    def running(self) -> bool:
        with self._lock:
            return self._alive

    def command(self, job: str, hold: dict, targets: list[dict]) -> None:
        """Hold `targets`, which have `point` and `where`, at one value."""
        self._submit(job, {"what": "command", "hold": hold, "targets": targets})

    def release(self, job: str, point: str, controllers: set[str]) -> None:
        """Release what is held on `controllers`: one point, or every point if `point` is blank."""
        with self._lock:
            if not self._alive:
                return
        self._submit(job, {"what": "release", "point": point, "controllers": controllers})

    def _submit(self, job: str, request: dict) -> None:
        with self._lock:
            if self._alive and self._stop.is_set():
                raise ValueError("group commands are being released. Try again in a moment")
            if self._alive and job != self._job:
                raise ValueError("another job has group commands running. Release them first")
            if job != self._job:
                self._problems = {}
            self._job = job
            self._queue.append(request)
            if not self._alive:
                self._stop.clear()
                self._alive = True
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        self._wake.set()

    def stop(self, wait: float = 0) -> None:
        """Release everything."""
        self._stop.set()
        self._wake.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    def status(self) -> dict:
        now = time.monotonic()
        with self._lock:
            return {
                "running": self._alive, "stopping": self._alive and self._stop.is_set(), "job": self._job,
                "busy": dict(self._busy) if self._busy else None,
                "items": [{"id": key, "controller": i["t"]["point"]["controller"], "point": i["ref"], "value": i["value"],
                           "left": max(0, round(i["end"] - now))} for key, i in self._items.items()],
                "problems": list(self._problems.values()),
            }

    # --- Thread ---

    def _run(self) -> None:
        try:
            while True:
                with self._lock:
                    if self._stop.is_set():
                        break
                    if not self._queue and not self._items:
                        self._alive = False  # under the lock, so a new request starts a new thread
                        return
                    request = self._queue.pop(0) if self._queue else None
                    self._wake.clear()
                if request is None:
                    self._release_due()
                    self._wake.wait(0.5)
                elif request["what"] == "command":
                    self._command_all(request["hold"], request["targets"])
                else:
                    self._release_all([
                        key for key, i in self._items.items()
                        if request["point"] in ("", i["ref"]) and i["t"]["point"]["controller"] in request["controllers"]])
        finally:
            if self._stop.is_set() or self._items:
                self._release_all(list(self._items))
                with self._lock:
                    self._queue.clear()
                    self._busy = None
                    self._alive = False

    def _command_all(self, hold: dict, targets: list[dict]) -> None:
        for n, t in enumerate(targets):
            if self._stop.is_set():
                break
            self._set_busy("command", hold["point"], n, len(targets))
            self._command(t, hold)
            self._release_due()
        self._set_busy()

    def _command(self, t: dict, hold: dict) -> None:
        point, where = t["point"], t["where"]
        key, old, problem = point["id"], self._items.get(point["id"]), ""
        new = {"t": t, "ref": hold["point"], "value": hold["value"], "end": time.monotonic() + hold["minutes"] * 60}
        try:
            if old is None or not self.ops.has_override(point, old["t"]["where"]):
                obj = self.ops.inspect_point(point, where)
                if obj["priority_array"] is not None and obj["priority_8"] is not None:
                    raise ValueError("already overridden at priority 8, so it was left alone")
            res = self.ops.command_point(point, where, hold["value"])
            problem = res["warning"]
            old = None  # the new value took effect
        except Exception as exc:  # one box that is off must not stop the others
            problem = str(exc) or type(exc).__name__
        # A command whose reply was lost may still have worked, so go by the ledger
        with self._lock:
            if self.ops.has_override(point, where):
                self._items[key] = old or new
            else:
                self._items.pop(key, None)
        self._note(point, hold["point"], problem)

    def _release_due(self) -> None:
        now = time.monotonic()
        gone = [k for k, i in self._items.items() if not self.ops.has_override(i["t"]["point"], i["t"]["where"])]
        with self._lock:
            for key in gone:  # someone released it from another screen
                del self._items[key]
        self._release_all([k for k, i in self._items.items() if i["end"] <= now])

    def _release_all(self, keys: list[str]) -> None:
        for n, key in enumerate(reversed(keys)):
            item = self._items[key]
            self._set_busy("release", item["ref"], n, len(keys))
            problem = self._release(item["t"])
            with self._lock:
                del self._items[key]
            self._note(item["t"]["point"], item["ref"], problem, stuck=bool(problem))
        if keys:
            self._set_busy()

    def _release(self, t: dict) -> str:
        problem = ""
        for attempt in range(RELEASE_TRIES):
            try:
                if self.ops.has_override(t["point"], t["where"]):
                    self.ops.release_point(t["point"], t["where"])
                return ""
            except Exception as exc:
                problem = f"could not be released: {exc}"
                if attempt < RELEASE_TRIES - 1:
                    time.sleep(RETRY_S)
        return problem

    def _set_busy(self, what: str = "", point: str = "", done: int = 0, total: int = 0) -> None:
        with self._lock:
            self._busy = {"what": what, "point": point, "done": done, "total": total} if what else None

    def _note(self, point: dict, ref: str, problem: str, *, stuck: bool = False) -> None:
        key = (point["controller"], ref)
        with self._lock:
            self._problems.pop(key, None)
            if problem:
                self._problems[key] = {"controller": key[0], "point": ref, "detail": problem, "stuck": stuck}
