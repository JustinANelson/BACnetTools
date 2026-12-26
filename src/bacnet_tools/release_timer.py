"""Releases timed overrides when their time is up (I/O adapter).

The release time is kept in the override ledger, so Release All and every other way of releasing still work.
Only overrides made by this run of the program are released: after a restart the computer may be at another
site, where the same address is a different controller.
"""

from __future__ import annotations

import datetime
import threading
import time
from typing import Callable

from .ledger import OverrideLedger, timed_slots

POLL_S = 0.5
RETRY_S = 20.0  # a controller that does not answer is asked again, for as long as the program runs


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def until_iso(minutes: float | None) -> str:
    """When an override made now for `minutes` ends, or blank if it has no time limit."""
    if minutes is None:
        return ""
    end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes)
    return end.isoformat(timespec="seconds")


def seconds_left(until: str) -> int:
    end, now = (datetime.datetime.fromisoformat(t) for t in (until, now_iso()))
    return max(0, round((end - now).total_seconds()))


class ReleaseTimer:
    """`send` gives one ledger entry's priority slot back to the controller, and raises if it could not."""

    def __init__(self, ledger: OverrideLedger, send: Callable[[dict], None]) -> None:
        self.ledger = ledger
        self.send = send
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._alive = False
        self._failed: dict[int, tuple[str, float]] = {}  # entry id -> what went wrong, when to try again

    def start(self) -> None:
        """Call after recording a timed override."""
        with self._lock:
            if self._alive:
                return
            self._alive = True
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def status(self) -> dict[int, dict]:
        """By ledger entry id: seconds left, and why a release that is due has not worked yet."""
        return {h["entry"]["id"]: {"left": seconds_left(h["entry"]["until_iso"]), "release_error": self._failed.get(h["entry"]["id"], ("",))[0]}
                for h in timed_slots(self.ledger.active())}

    def close(self) -> None:
        """The program is closing, so nothing would be left to release these later."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(15)
        for held in timed_slots(self.ledger.active()):
            if not self._release(held):
                self._release(held)

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            with self._lock:  # start() must not see a thread that has already decided to end
                held = timed_slots(self.ledger.active())
                if not held:
                    self._alive = False
                    return
            for h in held:
                due = h["entry"]["until_iso"] <= now_iso()
                if due and time.monotonic() >= self._failed.get(h["entry"]["id"], ("", 0.0))[1] and not self._stop.is_set():
                    # An earlier release may have taken a while, and the tech can have changed this one meanwhile
                    if any(x["entry"]["id"] == h["entry"]["id"] for x in timed_slots(self.ledger.active())):
                        self._release(h)
        with self._lock:
            self._alive = False

    def _release(self, held: dict) -> bool:
        key = held["entry"]["id"]
        try:
            self.send(held["entry"])
        except Exception as exc:  # one dead controller must not block the rest
            self._failed[key] = (str(exc) or type(exc).__name__, time.monotonic() + RETRY_S)
            return False
        self._failed.pop(key, None)
        # By id, so that a command sent at this very moment stays on record
        for entry_id in held["ids"]:
            self.ledger.mark_released(entry_id)
        return True
