"""Restarts one controller at a time and watches it come back (I/O adapter around restart.py).

A password is kept only in this object, for the controller that accepted it, until the
program closes. It must never reach a status, an error, a job file or a log.
"""

from __future__ import annotations

import contextlib
import threading
import time

from .bip.client import read_restart_time, reinitialize_device
from .recorder import _Worker
from .restart import describe, judge, read_reply

WARMSTART = 1
CHECK_EVERY = 1.0
CHECK_TIMEOUT = 1.0


def _device(where: dict) -> tuple:
    return where["ip"], where["port"], where["dnet"], where["dadr"], where["device_instance"]


class Restarter(_Worker):
    busy = "another controller is still restarting. Wait for it to come back first"

    def __init__(self, ops) -> None:
        super().__init__(ops)
        self._passwords: dict[tuple, str] = {}
        self._sending = threading.Lock()
        self._target: tuple | None = None

    def restarting(self, where: dict) -> bool:
        """True from just before the request is sent until the controller is back or given up on."""
        return self._target == _device(where)

    def restart(self, job: str, name: str, where: dict, password: str | None) -> dict:
        """Send one restart request. Returns `{"password": why}` if the controller wants a different password."""
        if not self._sending.acquire(blocking=False):
            raise ValueError(self.busy)
        try:
            if self.running():
                raise ValueError(self.busy)
            device = _device(where)
            password = password or self._passwords.get(device)
            before = self._start_time(where)
            self._target = device
            try:
                accepted, why = self._send(where, password)
                if accepted == "accepted":
                    if password:
                        self._passwords[device] = password
                elif accepted == "password":
                    self._passwords.pop(device, None)
                    return {"password": why}
                elif accepted == "refused":
                    raise ValueError(f"{name}: {why}")
                self._start(lambda: {"id": 0, "job": job, "controller": name, "outcome": "", "text": ""},
                            self._watch, (name, where, before))
            finally:
                if not self.running():
                    self._target = None
            return {}
        finally:
            self._sending.release()

    def _send(self, where: dict, password: str | None) -> tuple[str, str]:
        try:
            reply = reinitialize_device(where["ip"], WARMSTART, password=password, **self.ops._link(where))
        except TimeoutError:  # it may have restarted before it could answer, so watch it rather than ask again
            return "unanswered", ""
        return read_reply(reply, password is not None)

    def _start_time(self, where: dict) -> bytes | None:
        with contextlib.suppress(OSError, ValueError):
            return read_restart_time(where["ip"], where["device_instance"], timeout=CHECK_TIMEOUT, **self.ops._link(where))
        return None

    def _watch(self, _id: int, name: str, where: dict, before: bytes | None) -> None:
        begin, went_quiet, outcome, seconds = time.monotonic(), False, None, 0.0
        try:
            while outcome is None:
                if self._stop.wait(CHECK_EVERY):
                    outcome = "stopped"
                    break
                online = False
                with contextlib.suppress(OSError, ValueError):
                    self.ops._verify_identity({"controller": name}, where, timeout=CHECK_TIMEOUT)
                    online = True
                went_quiet = went_quiet or not online
                now = self._start_time(where) if online and before is not None else None
                seconds = time.monotonic() - begin
                outcome = judge(seconds, online=online, went_quiet=went_quiet, new_start=None if now is None else now != before)
            self._update(outcome=outcome, text=describe(name, outcome, seconds))
        except Exception as exc:
            self._update(outcome="unsure", text=f"{name} could not be watched: {exc}")
        finally:
            self._target = None
