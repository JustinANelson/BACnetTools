"""Pure override safety ledger (domain module: no I/O, no clocks, no randomness)."""

from __future__ import annotations

from dataclasses import asdict, dataclass


def _csv_cell(val: object) -> str:
    s = "" if val is None else str(val)
    if any(ch in s for ch in (",", '"', "\n", "\r")):
        return '"' + s.replace('"', '""') + '"'
    return s


@dataclass
class OverrideEntry:
    id: int
    ts_iso: str
    transport: str
    target: str
    port: int | None
    dnet: int | None
    dadr: str
    obj_type: str | int
    instance: int
    prop_id: int
    priority: int | None
    old_value: object
    new_value: object
    released: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class OverrideLedger:
    """Tracks active and released BACnet overrides for audit and bulk release."""

    def __init__(self) -> None:
        self._entries: list[OverrideEntry] = []
        self._next_id = 1

    def record(
        self,
        *,
        ts_iso: str = "",
        transport: str = "ip",
        target: str,
        port: int | None = None,
        dnet: int | None = None,
        dadr: str = "",
        obj_type: str | int,
        instance: int,
        prop_id: int = 85,
        priority: int | None = 8,
        old_value: object = None,
        new_value: object = None,
    ) -> dict:
        entry = OverrideEntry(
            id=self._next_id,
            ts_iso=str(ts_iso),
            transport=str(transport),
            target=str(target),
            port=int(port) if port is not None else None,
            dnet=int(dnet) if dnet is not None else None,
            dadr=str(dadr or ""),
            obj_type=obj_type,
            instance=int(instance),
            prop_id=int(prop_id),
            priority=int(priority) if priority is not None else None,
            old_value=old_value,
            new_value=new_value,
            released=False,
        )
        self._next_id += 1
        self._entries.append(entry)
        return entry.to_dict()

    def mark_released(self, entry_id: int) -> bool:
        for e in self._entries:
            if e.id == int(entry_id):
                e.released = True
                return True
        return False

    def active(self) -> list[dict]:
        return [e.to_dict() for e in self._entries if not e.released]

    def all_entries(self) -> list[dict]:
        return [e.to_dict() for e in self._entries]

    def clear(self) -> None:
        self._entries.clear()
        self._next_id = 1

    def to_csv(self) -> str:
        cols = (
            "id",
            "ts_iso",
            "transport",
            "target",
            "port",
            "dnet",
            "dadr",
            "obj_type",
            "instance",
            "prop_id",
            "priority",
            "old_value",
            "new_value",
            "released",
        )
        lines = [",".join(cols)]
        for e in self._entries:
            d = e.to_dict()
            lines.append(",".join(_csv_cell(d[c]) for c in cols))
        return "\n".join(lines) + "\n"
