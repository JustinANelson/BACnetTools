"""Background snapshots and trends for a job (I/O adapter around snapshot.py and trend.py).

Both only read. Everything is written to the job file as it arrives, so closing the
program part way loses nothing that was already recorded.
"""

from __future__ import annotations

import threading
import time

from .job_store import Job
from .trend import trend_point


class _Worker:
    """One background task at a time. `ops` is the JobApi, which knows how to reach a point."""

    busy = ""

    def __init__(self, ops) -> None:
        self.ops = ops
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict = {}

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, wait: float = 0) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    def status(self) -> dict:
        with self._lock:
            return {"running": self.running(), "stopping": self.running() and self._stop.is_set(), **self._state}

    def _update(self, **values) -> None:
        with self._lock:
            self._state.update(values)

    def _start(self, make_state, target, args) -> int:
        """`make_state` creates the row in the job file, so it runs only once nothing else is going."""
        with self._lock:
            if self.running():
                raise ValueError(self.busy)
            self._stop.clear()
            self._state = {**make_state(), "error": ""}
            self._thread = threading.Thread(target=target, args=(self._state["id"], *args), daemon=True)
            self._thread.start()
            return self._state["id"]


class SnapshotTaker(_Worker):
    busy = "a snapshot is already being taken"

    def start(self, job: Job, targets: list[dict], label: str, initials: str) -> int:
        """Read every point on each of `targets`, which hold `controller` and `where`."""
        return self._start(
            lambda: {"id": job.add_snapshot(label, initials, len(targets)), "job": job.path.stem, "total": len(targets),
                     "done": 0, "controller": targets[0]["controller"]},
            self._run, (job, targets))

    def _run(self, snapshot_id: int, job: Job, targets: list[dict]) -> None:
        for n, t in enumerate(targets):
            if self._stop.is_set():
                break
            self._update(controller=t["controller"], done=n)
            try:
                snap = self.ops.snapshot(t["controller"], t["where"])
            except Exception as exc:  # one controller that is off must not lose the others
                snap = {"error": str(exc) or type(exc).__name__}
            try:
                job.add_snapshot_data(snapshot_id, t["controller"], snap)
            except Exception as exc:
                self._update(error=f"the snapshot could not be saved: {exc}")
                break
            self._update(done=n + 1)


class TrendRecorder(_Worker):
    busy = "a trend is already being recorded. Stop it before starting another"

    def start(self, job: Job, trend: dict, targets: list[dict]) -> int:
        """Record `targets`, which hold `point` and `where`, as `trend` asks."""
        head = {**trend, "points": [trend_point(t["point"]) for t in targets]}
        return self._start(
            lambda: {"id": job.add_trend(head), "job": job.path.stem, "name": trend["name"], "count": 0, "missed": ""},
            self._run, (job, trend, targets))

    def _run(self, trend_id: int, job: Job, trend: dict, targets: list[dict]) -> None:
        begin = time.monotonic()
        end, due, count, reason = begin + trend["minutes"] * 60, begin, 0, "finished"
        try:
            while True:
                at = time.monotonic() - begin
                values, missed = self._read(targets)
                if self._stop.is_set() and count:  # this round was cut short, so its blanks mean nothing
                    reason = "stopped"
                    break
                job.add_sample(trend_id, round(at, 1), values)
                count += 1
                self._update(count=count, missed=missed)
                # Keep to the schedule, but skip readings that are already late
                due = max(due + trend["every"], time.monotonic())
                if due > end:
                    self._stop.wait(max(0, end - time.monotonic()))
                    reason = "stopped" if self._stop.is_set() else "finished"
                    break
                if self._stop.wait(due - time.monotonic()):
                    reason = "stopped"
                    break
        except Exception as exc:
            reason = f"stopped by an error: {exc}"
            self._update(error=str(exc))
        try:
            job.end_trend(trend_id, reason)
        except Exception as exc:
            self._update(error=str(exc))

    def _read(self, targets: list[dict]) -> tuple[list, str]:
        """One value per target, and the first problem. A silent controller is asked once per round, not once per point."""
        silent: set[str] = set()
        values, problem = [], ""
        for t in targets:
            name, value = t["point"]["controller"], None
            if name not in silent and not self._stop.is_set():
                try:
                    value = self.ops.read_value(t["point"], t["where"])
                    if value is None:
                        problem = problem or f"{name} {t['point']['name']} gave no reading"
                except (TimeoutError, OSError):
                    silent.add(name)
                    problem = problem or f"{name} did not answer"
            values.append(value)
        return values, problem
