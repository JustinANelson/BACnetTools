"""Override ledger persistence adapter (~/.bacnet_tools/ledger.db, SQLite).

Overrides stay on controllers after BACnetTools exits, so the record of them has to
survive a restart. SQLite transactions let the web UI and shell share one ledger.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from .ledger import OverrideEntry, OverrideLedger
from .profiles import data_root

_STORAGE_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError)


class PersistentOverrideLedger(OverrideLedger):
    """OverrideLedger whose operations each run as one transaction on the database file.

    If the file cannot be used, the ledger carries on in memory and `error` says why:
    losing persistence must never hide an override that was just written to a device.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__()
        self.path = Path(path) if path is not None else data_root() / "ledger.db"
        self._lock = threading.RLock()

    def _transact(self, op, *, write: bool):
        with self._lock:
            if self.error is not None:
                return op()
            db = None
            try:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
                    db.execute("CREATE TABLE IF NOT EXISTS overrides (id INTEGER PRIMARY KEY, entry TEXT NOT NULL)")
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    rows = db.execute("SELECT entry FROM overrides ORDER BY id").fetchall()
                    entries = [OverrideEntry(**json.loads(row[0])) for row in rows]
                    self._entries = entries
                    self._next_id = max((e.id for e in entries), default=0) + 1
                except _STORAGE_ERRORS as exc:
                    self.error = f"override ledger is not being saved: {exc}"
                    return op()
                result = op()
                if write:
                    try:
                        db.execute("DELETE FROM overrides")
                        db.executemany(
                            "INSERT INTO overrides (id, entry) VALUES (?, ?)",
                            [(e.id, json.dumps(e.to_dict())) for e in self._entries],
                        )
                        db.execute("COMMIT")
                    except _STORAGE_ERRORS as exc:
                        self.error = f"override ledger is not being saved: {exc}"
                return result
            finally:
                if db is not None:
                    db.close()  # rolls back anything uncommitted

    def record(self, **fields) -> dict:
        return self._transact(lambda: super(PersistentOverrideLedger, self).record(**fields), write=True)

    def release_slot(self, **slot) -> int:
        return self._transact(lambda: super(PersistentOverrideLedger, self).release_slot(**slot), write=True)

    def mark_released(self, entry_id: int) -> bool:
        return self._transact(lambda: super(PersistentOverrideLedger, self).mark_released(entry_id), write=True)

    def dismiss(self, entry_ids: list[int]) -> int:
        return self._transact(lambda: super(PersistentOverrideLedger, self).dismiss(entry_ids), write=True)

    def clear(self) -> None:
        self._transact(lambda: super(PersistentOverrideLedger, self).clear(), write=True)

    def active(self) -> list[dict]:
        return self._transact(lambda: super(PersistentOverrideLedger, self).active(), write=False)

    def all_entries(self) -> list[dict]:
        return self._transact(lambda: super(PersistentOverrideLedger, self).all_entries(), write=False)

    def to_csv(self) -> str:
        return self._transact(lambda: super(PersistentOverrideLedger, self).to_csv(), write=False)
