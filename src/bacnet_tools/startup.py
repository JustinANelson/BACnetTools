"""Pure startup rules (domain module): checklists for every unit, and what the controllers say about themselves.

Startup itself is usually done with the manufacturer's tool, so a checklist records what was done there
and when the unit was handed over. No I/O, no clocks.
"""

from __future__ import annotations

from .pointlist import TYPE_LABELS, _clean, _csv, _header_key, _key, parse_table

# BACnetDeviceStatus
SYSTEM_STATUS = ("operational", "operational, read only", "download required", "download in progress", "not operational", "backup in progress")
OUTCOMES = {"pass": "Done", "fail": "Problem", "na": "N/A", "": "Not done"}
MAX_ITEMS = 40


def starter_checklists() -> list[dict]:
    """An example that follows a unit from installation to handoff. Meant to be edited."""
    return [{"name": "Controller startup", "types": [], "items": [{"id": None, "text": t} for t in (
        "Installed and labeled",
        "Power checked and on",
        "Field wiring checked",
        "Network connected and address set",
        "Application loaded with vendor tool",
        "Vendor startup and calibration done",
        "Handed over for checkout",
    )]}]


def clean_checklist(raw: dict, old: dict | None = None) -> dict:
    """Check a checklist. Items keep their id when reworded or moved, so what was marked stays with them."""
    name = _clean(raw.get("name"))[:80]
    if not name:
        raise ValueError("enter a name for the checklist")
    types = raw.get("types") or []
    if isinstance(types, str):
        types = types.split(",")
    known = {i["id"] for i in (old or {}).get("items", [])}
    next_id = (old or {}).get("next_item", 1)
    items, seen = [], set()
    for item in raw.get("items") or []:
        text = _clean(item.get("text"))[:200]
        if not text:
            continue
        if _key(text) in seen:
            raise ValueError(f"{text} is in the checklist twice")
        seen.add(_key(text))
        item_id = item.get("id")
        if item_id not in known:
            item_id, next_id = next_id, next_id + 1
        known.discard(item_id)
        items.append({"id": item_id, "text": text})
    if not items:
        raise ValueError("add at least one item")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"use at most {MAX_ITEMS} items")
    return {"name": name, "types": list(dict.fromkeys(t for t in map(_clean, types) if t)), "items": items, "next_item": next_id}


def parse_equipment(text: str) -> list[dict]:
    """Read pasted equipment, one per line, as `name, type, location`. A title row is skipped."""
    out: dict[str, dict] = {}
    for n, row in enumerate(parse_table(text)):
        cells = [_clean(c) for c in [*row, "", "", ""][:3]]
        if n == 0 and _header_key(cells[0]) in ("name", "equipment", "equipment name", "controller", "unit", "tag"):
            continue
        if cells[0]:
            out[_key(cells[0])] = dict(zip(("name", "type", "location"), (c[:100] for c in cells)))
    if not out:
        raise ValueError("enter at least one piece of equipment")
    return list(out.values())


def equipment_rows(controllers: list[str], equipment: dict[str, dict], marks: list[dict], devices: dict[str, dict]) -> list[dict]:
    """Every unit on the job: controllers in the points list, then equipment that has no points.

    Units that were marked but have left the list are kept, so their record stays in view.
    """
    names = dict.fromkeys([*controllers, *equipment, *(m["equipment"] for m in marks)])
    listed = set(controllers)
    return [
        {"name": n, "type": (equipment.get(n) or {}).get("type", ""), "location": (equipment.get(n) or {}).get("location", ""),
         "listed": n in listed, "device": devices.get(n)}
        for n in names if n in listed or not (equipment.get(n) or {}).get("removed")
    ]


def applies(checklist: dict, unit: dict) -> bool:
    return not checklist["types"] or _key(unit["type"]) in {_key(t) for t in checklist["types"]}


def mark_key(checklist_id: int, item_id: int, name: str) -> str:
    return f"{checklist_id}:{item_id}:{name}"


def latest_marks(marks: list[dict]) -> dict[str, dict]:
    """The current mark for each item on each unit. A cleared mark counts as not done."""
    last = {mark_key(m["checklist"], m["item"], m["equipment"]): m for m in marks}
    return {k: m for k, m in last.items() if m["outcome"]}


def cells(checklists: list[dict], units: list[dict], marks: dict[str, dict]) -> list[dict]:
    """One entry per item that applies to a unit."""
    return [
        {"checklist": c, "item": i, "unit": u, "mark": marks.get(mark_key(c["id"], i["id"], u["name"]))}
        for c in checklists for u in units if applies(c, u) for i in c["items"]
    ]


def startup_csv(rows: list[dict]) -> str:
    out = [["Equipment", "Type", "Location", "Checklist", "Item", "Status", "Marked by", "Marked at", "Note"]]
    for r in rows:
        m = r["mark"] or {"outcome": ""}
        out.append([r["unit"]["name"], r["unit"]["type"], r["unit"]["location"], r["checklist"]["name"], r["item"]["text"],
                    OUTCOMES[m["outcome"]], m.get("initials"), m.get("ts"), m.get("note")])
    return _csv(out)


def devices_csv(units: list[dict]) -> str:
    out = [["Controller", "Device instance", "Answered", "Checked at", "Vendor", "Model", "Firmware", "Application", "Status", "Description"]]
    for u in units:
        d = u["device"]
        if d:
            out.append([u["name"], d.get("instance"), "yes" if d["online"] else "no", d.get("ts"),
                        *(d.get(k) for k in ("vendor", "model", "firmware", "application", "status", "description"))])
    return _csv(out)


def device_notes(units: list[dict]) -> list[str]:
    """What stands out: silent controllers, ones that are not running, and versions that differ within a model."""
    notes = []
    known = [(u["name"], u["device"]) for u in units if u["device"]]
    silent = [n for n, d in known if not d["online"]]
    if silent:
        notes.append(f"Did not answer: {_names(silent)}")
    odd = [f"{n} ({d['status']})" for n, d in known if d["online"] and d.get("status") not in (None, "", "operational")]
    if odd:
        notes.append(f"Not running normally: {_names(odd)}")
    for field, word in (("firmware", "firmware"), ("application", "application version")):
        models: dict[tuple, dict[str, list[str]]] = {}
        for n, d in known:
            if d.get("model") and d.get(field):
                models.setdefault((d.get("vendor"), d["model"]), {}).setdefault(d[field], []).append(n)
        for (_vendor, model), versions in models.items():
            if len(versions) > 1:
                ranked = sorted(versions.items(), key=lambda v: (-len(v[1]), v[0]))
                rest = "; ".join(f"{v} on {_names(names)}" for v, names in ranked[1:])
                notes.append(f"{model} {word} differs: {ranked[0][0]} on {len(ranked[0][1])}, but {rest}")
    return notes


def _names(names: list[str]) -> str:
    return ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")


def points_from_device(name: str, instance: int, objects: list[dict], *, io_only: bool = False) -> list[dict]:
    """A points list for one controller, from the objects on it. Names are made unique, because the list needs them to be.

    `io_only` leaves out the value objects, which on many controllers are mostly internal.
    """
    out, used = [], set()
    for o in objects:
        kind = TYPE_LABELS.get(o["obj_type"])
        if kind is None or (io_only and kind in ("AV", "BV", "MSV")):
            continue
        address = f"{kind}-{o['instance']}"
        label = _clean(o.get("name")) or address
        if _key(label) in used:
            label = f"{label} ({address})"
        used.add(_key(label))
        units = o.get("unit_name") or ""
        out.append({
            "controller": name, "device_instance": instance, "name": label, "obj_type": kind, "instance": o["instance"],
            "units": "" if units == "no-units" else units, "description": "", "extra": {},
        })
    return out
