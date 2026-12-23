"""Pure reader for BACnet EDE files (Engineering Data Exchange), which many vendor tools export.

An EDE file lists every object of one or more devices, with numbers for types and units.
This turns it into an ordinary points list, so it goes through the same preview as any other list.
No I/O, no clocks.
"""

from __future__ import annotations

from .bacnet import ENGINEERING_UNITS
from .pointlist import COLUMNS, _clean, _header_key, _instance, _key, _number, format_address, parse_type

# Column titles vary a little between vendors and versions of the layout
_TITLES = {
    "device": ("device obj instance", "device object instance", "device obj inst", "device instance"),
    "name": ("object name",),
    "type": ("object type",),
    "instance": ("object instance",),
    "description": ("description",),
    "min": ("min present value",),
    "max": ("max present value",),
    "units": ("unit code", "units code"),
}
_REQUIRED = ("device", "name", "type", "instance")
_FIELDS = ("controller", "device_instance", "name", "description", "obj_type", "instance", "units", "min", "max")
OBJ_DEVICE = 8


def _find_columns(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    """The title row and the columns, or None if this is not an EDE file."""
    for n, row in enumerate(rows[:20]):
        titles = [_header_key(c) for c in row]
        found = {f: next(titles.index(t) for t in names if t in titles) for f, names in _TITLES.items() if any(t in titles for t in names)}
        marked = "keyname" in titles or "unit code" in titles or "device obj instance" in titles
        if marked and all(f in found for f in _REQUIRED):
            return n, found
    return None


def _limit(text: str) -> float | int | None:
    """A present-value limit. Many tools write the largest possible number to mean there is none."""
    try:
        v = _number(text)
    except ValueError:
        return None
    return v if v is not None and abs(v) < 1e30 else None


def ede_to_rows(rows: list[list[str]], controllers: dict[str, list[int]]) -> tuple[list[list[str]], list[str]] | None:
    """Turn EDE rows into points list rows with our own titles, and say what was left out.

    `controllers` holds the job's controller names and device instances. A device already in the job
    keeps its name there, so importing the file again revises the list.
    """
    found = _find_columns(rows)
    if found is None:
        return None
    header, cols = found

    def cell(row, field):
        c = cols.get(field)
        return _clean(row[c]) if c is not None and c < len(row) else ""

    body = [r for r in rows[header + 1:] if any(r) and not r[0].startswith("#")]
    names = {inst: name for name, ids in controllers.items() for inst in ids}
    taken = {_key(name): (ids[0] if ids else None) for name, ids in controllers.items()}

    def name_device(inst: int, name: str) -> None:
        if inst in names:
            return
        if taken.get(_key(name), inst) not in (inst, None):
            name = f"{name} ({inst})"
        names[inst], taken[_key(name)] = name, inst

    for row in body:
        inst = _instance(cell(row, "instance"))
        if _key(cell(row, "type")) in (str(OBJ_DEVICE), "device") and inst is not None and cell(row, "name"):
            name_device(inst, cell(row, "name"))

    points, used = [], set()
    other = unreadable = 0
    unknown_units: set[str] = set()
    for row in body:
        kind = parse_type(cell(row, "type"))
        if kind is None:
            other += _key(cell(row, "type")) not in (str(OBJ_DEVICE), "device")
            continue
        device, inst = _instance(cell(row, "device")), _instance(cell(row, "instance"))
        if device is None or inst is None:
            unreadable += 1
            continue
        name_device(device, f"Device {device}")
        p = {"controller": names[device], "device_instance": device, "obj_type": kind, "instance": inst,
             "description": cell(row, "description"), "units": "", "min": None, "max": None}
        name = cell(row, "name") or format_address(p)
        p["name"] = f"{name} ({format_address(p)})" if (device, _key(name)) in used else name
        used.add((device, _key(p["name"])))
        if kind in ("AI", "AO", "AV"):
            code = _instance(cell(row, "units"))
            if code in ENGINEERING_UNITS:
                p["units"] = "" if ENGINEERING_UNITS[code] == "no-units" else ENGINEERING_UNITS[code]
            elif cell(row, "units"):
                unknown_units.add(cell(row, "units"))
            lo, hi = _limit(cell(row, "min")), _limit(cell(row, "max"))
            if lo is not None and hi is not None and lo < hi:
                p["min"], p["max"] = lo, hi
        points.append(p)

    # A column that says nothing is left out, so it does not blank what the job already has
    fields = [f for f in _FIELDS if f not in ("description", "units", "min", "max") or any(p[f] not in (None, "") for p in points)]
    out = [[COLUMNS[f][0] for f in fields]]
    out += [["" if p[f] is None else str(p[f]) for f in fields] for p in points]
    notes = [f"This is an EDE file with {len({p['device_instance'] for p in points})} controller(s). "
             "It has no tolerances, so add them to the list if you need them"]
    if other:
        notes.append(f"{other} object(s) that are not points were left out, such as schedules and alarms")
    if unreadable:
        notes.append(f"{unreadable} row(s) had no usable device or object number, so they were left out")
    if unknown_units:
        notes.append(f"Unit code(s) not recognized, so units are blank there: {', '.join(sorted(unknown_units))}")
    return out, notes
