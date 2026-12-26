"""Pure override safety ledger (domain module: no I/O, no clocks, no randomness)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from .device import OBJECT_TYPE_BY_NAME, OBJECT_TYPE_NAMES

PRESENT_VALUE = 85
OUT_OF_SERVICE = 81
LOWEST_PRIORITY = 16  # BACnet applies a commandable write without a priority here


MAX_HOLD_MINUTES = 480


def hold_minutes(raw: object) -> float | None:
    """How long an override may last. Blank means until somebody releases it."""
    if raw in (None, ""):
        return None
    try:
        minutes = float(str(raw))
    except ValueError:
        minutes = math.nan
    if not 1 <= minutes <= MAX_HOLD_MINUTES:
        raise ValueError(f"release after 1 to {MAX_HOLD_MINUTES} minutes")
    return minutes


def _csv_cell(val: object) -> str:
    s = "" if val is None else str(val)
    if any(ch in s for ch in (",", '"', "\n", "\r")):
        return '"' + s.replace('"', '""') + '"'
    return s


def _type_key(obj_type: str | int) -> str:
    s = str(obj_type).strip().lower()
    return str(OBJECT_TYPE_BY_NAME.get(s, s))


def _dadr_key(dadr: str) -> str:
    """Normalize a station address: plain digits are a decimal MAC, anything else is hex."""
    s = str(dadr or "").strip().lower()
    if s.isdigit():
        return f"{int(s):02x}"
    return s.replace(":", "").replace("-", "")


def effective_priority(prop_id: int, priority: int | None) -> int | None:
    """Priority slot a write really lands in; None for properties without a priority array."""
    if int(prop_id) != PRESENT_VALUE:
        return None
    return int(priority) if priority not in (None, "") else LOWEST_PRIORITY


def is_release(prop_id: int, value: object, value_type: str | None = None) -> bool:
    """True if a write gives control back to the controller rather than overriding it."""
    if int(prop_id) == OUT_OF_SERVICE:
        return not value or str(value).strip().lower() == "false"
    return int(prop_id) == PRESENT_VALUE and (value is None or str(value_type or "").lower() == "null")


def release_command(entry: dict) -> dict:
    """Return the value/value_type/priority that undoes a ledger entry."""
    if int(entry["prop_id"]) == OUT_OF_SERVICE:
        return {"value": False, "value_type": "bool", "priority": None}
    return {"value": 0, "value_type": "null", "priority": effective_priority(entry["prop_id"], entry["priority"])}


def applied_writes(writes: list[tuple], response: dict | None) -> list[tuple[tuple, bool]]:
    """Work out which WritePropertyMultiple writes took effect, as `(write, confirmed)`.

    A device applies writes in order and stops at the first failure, so a failed
    request can still leave overrides behind. `response` is None if none arrived.
    """
    grouped: dict[tuple[int, int], list[tuple]] = {}
    for w in writes:  # same order as build_write_property_multiple puts them on the wire
        grouped.setdefault((int(w[0]), int(w[1])), []).append(w)
    ordered = [w for group in grouped.values() for w in group]
    if response and response.get("ok"):
        return [(w, True) for w in ordered]
    refused = response and (
        response.get("pdu") == "Reject" or str(response.get("error")).startswith("class=5 ")  # services
    )
    if refused:
        return []
    failed = (response or {}).get("first_failed")
    if failed is not None:
        for i, w in enumerate(ordered):
            if (int(w[0]), int(w[1]), int(w[2])) == tuple(failed):
                return [(x, True) for x in ordered[:i]]
    return [(w, False) for w in ordered]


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
    dismissed: bool = False
    confirmed: bool = True  # False: never acknowledged, so it may or may not be in effect
    link: str = ""  # MS/TP trunk the target MAC belongs to
    until_iso: str = ""  # when it is released by itself; blank if somebody has to do it
    device: int | None = None  # device instance at the target, if known, to check before a timed release

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def is_active(self) -> bool:
        return self.prop_id in (PRESENT_VALUE, OUT_OF_SERVICE) and not self.released and not self.dismissed

    @property
    def slot(self) -> tuple:
        return (
            self.transport, self.link, self.target.strip().lower(), self.port, self.dnet, _dadr_key(self.dadr),
            _type_key(self.obj_type), self.instance, self.prop_id, self.priority,
        )


def slot_key(*, transport: str, target: str, obj_type: str | int, instance: int, prop_id: int, priority: int | None,
             port: int | None = None, dnet: int | None = None, dadr: str = "", link: str = "") -> tuple:
    """Comparable identity of the priority slot a write lands in, equal to `OverrideEntry.slot`."""
    return OverrideEntry(
        0, "", transport, target, port, dnet, dadr, obj_type, instance, prop_id,
        effective_priority(prop_id, priority), None, None, link=link,
    ).slot


def timed_slots(active: list[dict]) -> list[dict]:
    """The priority slots this session has to release by itself: the `entry` in effect and every `ids` it replaces.

    A point can be commanded several times. Only the last command counts, so one without a time limit ends the timer.
    """
    slots: dict[tuple, list[dict]] = {}
    for e in active:
        key = slot_key(**{f: e[f] for f in (
            "transport", "target", "port", "dnet", "dadr", "link", "obj_type", "instance", "prop_id", "priority")})
        slots.setdefault(key, []).append(e)
    lasts = [(max(entries, key=lambda e: e["id"]), entries) for entries in slots.values()]
    return [{"entry": last, "ids": [e["id"] for e in entries]} for last, entries in lasts if last["this_session"] and last["until_iso"]]


class OverrideLedger:
    """Tracks active and released BACnet overrides for audit and bulk release."""

    def __init__(self) -> None:
        self._entries: list[OverrideEntry] = []
        self._next_id = 1
        self._session_ids: set[int] = set()
        self.error: str | None = None

    def _view(self, entry: OverrideEntry) -> dict:
        key = _type_key(entry.obj_type)
        name = OBJECT_TYPE_NAMES.get(int(key), f"object-{key}") if key.isdigit() else key
        return {**entry.to_dict(), "type_name": name, "this_session": entry.id in self._session_ids}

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
        prop_id: int = PRESENT_VALUE,
        priority: int | None = None,
        old_value: object = None,
        new_value: object = None,
        confirmed: bool = True,
        link: str = "",
        until_iso: str = "",
        device: int | None = None,
    ) -> dict:
        """Record a write. An omitted priority is stored as the slot BACnet really uses (16)."""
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
            priority=effective_priority(prop_id, priority),
            old_value=old_value,
            new_value=new_value,
            confirmed=bool(confirmed),
            link=str(link or ""),
            until_iso=str(until_iso or ""),
            device=int(device) if device is not None else None,
        )
        self._next_id += 1
        self._entries.append(entry)
        self._session_ids.add(entry.id)
        return self._view(entry)

    def release_slot(
        self,
        *,
        transport: str = "ip",
        target: str,
        port: int | None = None,
        dnet: int | None = None,
        dadr: str = "",
        obj_type: str | int,
        instance: int,
        prop_id: int = PRESENT_VALUE,
        priority: int | None = None,
        link: str = "",
    ) -> int:
        """Mark every active entry for one point and priority slot released; return how many."""
        slot = OverrideEntry(
            id=0, ts_iso="", transport=str(transport), target=str(target),
            port=int(port) if port is not None else None, dnet=int(dnet) if dnet is not None else None,
            dadr=str(dadr or ""), obj_type=obj_type, instance=int(instance), prop_id=int(prop_id),
            priority=effective_priority(prop_id, priority), old_value=None, new_value=None, link=str(link or ""),
        ).slot
        hits = [e for e in self._entries if e.is_active and e.slot == slot]
        for e in hits:
            e.released = True
        return len(hits)

    def mark_released(self, entry_id: int) -> bool:
        for e in self._entries:
            if e.id == int(entry_id):
                e.released = True
                return True
        return False

    def dismiss(self, entry_ids: list[int]) -> int:
        """Stop tracking entries that cannot be released (they stay in the audit export)."""
        ids = {int(i) for i in entry_ids}
        hits = [e for e in self._entries if e.id in ids and e.is_active]
        for e in hits:
            e.dismissed = True
        return len(hits)

    def active(self) -> list[dict]:
        return [self._view(e) for e in self._entries if e.is_active]

    def all_entries(self) -> list[dict]:
        return [self._view(e) for e in self._entries]

    def clear(self) -> None:
        self._entries.clear()
        self._next_id = 1
        self._session_ids.clear()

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
            "dismissed",
            "confirmed",
            "link",
            "until_iso",
        )
        lines = [",".join(cols)]
        for e in self._entries:
            d = e.to_dict()
            lines.append(",".join(_csv_cell(d[c]) for c in cols))
        return "\n".join(lines) + "\n"
