"""Pure points-list rules for point checkout: parsing, revisions, comparison and progress.

Domain module: no I/O, no clocks, no randomness.

A points list changes many times during a project, so a revision is matched to the
points already in the job. Test results stay with their point, and a point whose
address, units, range or controller changed after it was tested needs a retest.
"""

from __future__ import annotations

import csv
import math
import re

TYPE_CODES = {"AI": 0, "AO": 1, "AV": 2, "BI": 3, "BO": 4, "BV": 5, "MSI": 13, "MSO": 14, "MSV": 19}
TYPE_LABELS = {code: label for label, code in TYPE_CODES.items()}
COMMAND_TYPES = frozenset({"AO", "AV", "BO", "BV", "MSO", "MSV"})
MAX_INSTANCE = 4194302

_TYPE_WORDS = {
    "analoginput": "AI", "analogoutput": "AO", "analogvalue": "AV",
    "binaryinput": "BI", "binaryoutput": "BO", "binaryvalue": "BV",
    "digitalinput": "BI", "digitaloutput": "BO", "digitalvalue": "BV", "di": "BI", "do": "BO", "dv": "BV",
    "multistateinput": "MSI", "multistateoutput": "MSO", "multistatevalue": "MSV",
    "mi": "MSI", "mo": "MSO", "mv": "MSV",
    **{label.lower(): label for label in TYPE_CODES},
}

ID_HEADER = "BACnetTools ID"
# field -> (column title we write, other titles we recognize)
COLUMNS = {
    "id": (ID_HEADER, ()),
    "controller": ("Controller", (
        "controller name", "device", "device name", "panel", "equipment", "equipment name", "equip", "system", "ddc",
    )),
    "device_instance": ("Device instance", ("device id", "bacnet device id", "device instance number", "bacnet id")),
    "name": ("Point name", ("point", "name", "object name", "point tag", "tag", "tag name", "bacnet name")),
    "description": ("Description", ("point description", "desc", "object description")),
    "obj_type": ("Object type", ("type", "point type", "io type", "bacnet type", "bacnet object type")),
    "instance": ("Instance", ("object instance", "instance number", "object number", "bacnet instance", "inst")),
    "address": ("Address", ("object", "object id", "point address", "bacnet address", "bacnet object", "object identifier")),
    "units": ("Units", ("unit", "engineering units", "eng units", "uom")),
    "min": ("Min", ("minimum", "low", "range low", "low range", "range min", "min value")),
    "max": ("Max", ("maximum", "high", "range high", "high range", "range max", "max value")),
    "range": ("Range", ("span", "sensor range")),
    "tolerance": ("Tolerance", ("tol", "accuracy")),
}
EXPORT_FIELDS = [f for f in COLUMNS if f not in ("address", "range")]
EDITABLE_FIELDS = [f for f in EXPORT_FIELDS if f != "id"]
_BLANKS = {"", "-", "--", "n/a", "na", "tbd", "none"}

_UNIT_ALIASES = {
    "f": "degf", "fahrenheit": "degf", "degreesfahrenheit": "degf", "degreesf": "degf",
    "c": "degc", "celsius": "degc", "degreescelsius": "degc", "degreesc": "degc",
    "percent": "%", "pct": "%", "%open": "%", "percentopen": "%", "rh": "%rh", "percentrh": "%rh", "percentrelativehumidity": "%rh",
    "inwc": "inh2o", "inwg": "inh2o", "iwc": "inh2o", "iwg": "inh2o", "\"wc": "inh2o", "\"wg": "inh2o",
    "volts": "v", "vdc": "v", "amps": "a", "nounits": "", "none": "", "n/a": "", "-": "",
}


def _clean(value: object) -> str:
    return " ".join(str("" if value is None else value).split())


def _key(value: object) -> str:
    return _clean(value).casefold()


def _header_key(value: object) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())


_HEADER_FIELDS = {_header_key(t): f for f, (title, others) in COLUMNS.items() for t in (title, *others)}


def unit_key(units: object) -> str:
    """Reduce a unit to a comparable form, so `°F`, `Deg F` and `degF` are the same."""
    s = _key(units).replace("°", "deg").replace(" ", "").replace(".", "").replace("_", "").replace("-", "")
    return _UNIT_ALIASES.get(s, s)


def parse_type(text: object) -> str | None:
    s = _key(text)
    if s.isdigit():
        return TYPE_LABELS.get(int(s))
    return _TYPE_WORDS.get(re.sub(r"[^a-z]", "", s))


def parse_address(text: object) -> tuple[str, int] | None:
    """Parse `AI-1`, `ai 1`, `analog-input:1` or `0,1` into a type label and an instance."""
    m = re.fullmatch(r"(.*?)[\s:,._#-]*(\d+)", _clean(text))
    kind = parse_type(m[1]) if m else None
    if kind is None or int(m[2]) > MAX_INSTANCE:
        return None
    return kind, int(m[2])


def _number(text: object) -> float | None:
    s = _clean(text)
    if s.lower() in _BLANKS:
        return None
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d*)?", s):
        s = s.replace(",", "")
    s = s.removesuffix("%").strip()
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", s) or not math.isfinite(float(s)):
        raise ValueError(f"{s!r} is not a number")
    v = float(s)
    return int(v) if v.is_integer() else v


def _range(text: object) -> tuple[float | None, float | None]:
    s = _clean(text)
    if s.lower() in _BLANKS:
        return None, None
    num = r"([+-]?\d+(?:\.\d+)?)"
    m = re.match(rf"{num}\s*(?:-|to|\.\.|–|/)\s*{num}(?![\d.])", s, re.IGNORECASE)
    if not m:
        raise ValueError(f"range {s!r} is not like 0-100")
    return _number(m[1]), _number(m[2])


def format_address(point: dict) -> str:
    if not point.get("obj_type") or point.get("instance") is None:
        return ""
    return f"{point['obj_type']}-{point['instance']}"


# --- Reading a list ---------------------------------------------------------

def parse_table(text: str) -> list[list[str]]:
    """Split pasted spreadsheet cells or CSV text into rows (tab, comma or semicolon separated)."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    sample = [ln for ln in lines if ln.strip()][:20]
    if sum("\t" in ln for ln in sample) * 2 >= max(1, len(sample)):
        delim = "\t"
    else:
        delim = ";" if sum(ln.count(";") for ln in sample) > sum(ln.count(",") for ln in sample) else ","
    try:
        return [[c.strip() for c in row] for row in csv.reader([ln + "\n" for ln in lines], delimiter=delim)]
    except csv.Error as exc:
        raise ValueError(f"could not read the list: {exc}") from exc


def guess_columns(rows: list[list[str]], remembered: dict[str, str] | None = None) -> dict:
    """Find the header row and which column holds which field.

    `remembered` maps field to header text from the last import, for lists with unusual titles.
    """
    known = {_header_key(title): f for f, title in (remembered or {}).items()}
    best: dict = {"header_row": 0, "mapping": {}}
    for i, row in enumerate(rows[:20]):
        mapping: dict[str, int] = {}
        for lookup in (known, _HEADER_FIELDS):
            for col, cell in enumerate(row):
                f = lookup.get(_header_key(cell)) if cell else None
                if f and f not in mapping and col not in mapping.values():
                    mapping[f] = col
        if len(mapping) > len(best["mapping"]):
            best = {"header_row": i, "mapping": mapping}
    best["headers"] = rows[best["header_row"]] if rows else []
    return best


def read_points(rows: list[list[str]], header_row: int, mapping: dict[str, int], default_controller: str = "") -> dict:
    """Turn rows into points. A point only holds the fields this list has a column for."""
    if "name" not in mapping:
        raise ValueError("choose which column holds the point name")
    if "controller" not in mapping and not _clean(default_controller):
        raise ValueError("choose which column holds the controller, or enter one controller name for the whole list")
    headers = rows[header_row] if header_row < len(rows) else []
    extras = {c: h for c, h in enumerate(headers) if h and c not in mapping.values()}
    points: list[dict] = []
    errors: list[str] = []
    warnings: list[str] = []
    names: dict[tuple, int] = {}
    addresses: dict[tuple, int] = {}
    filled = skipped = 0
    controller = _clean(default_controller)

    for n, row in enumerate(rows[header_row + 1:], start=header_row + 2):
        def cell(f, row=row):
            c = mapping.get(f)
            return _clean(row[c]) if c is not None and 0 <= c < len(row) else ""

        if cell("controller"):
            controller = cell("controller")
        if not cell("name"):
            if any(cell(f) for f in ("address", "instance")):
                errors.append(f"row {n}: no point name")
            elif any(row):
                skipped += 1
            continue
        if not controller:
            errors.append(f"row {n}: no controller")
            continue
        if "controller" in mapping and not cell("controller"):
            filled += 1
        p: dict = {"controller": controller, "name": cell("name"), "extra": {}}
        for c, h in extras.items():
            p["extra"][h] = row[c] if c < len(row) else ""
        for f in ("id", "description", "units"):
            if f in mapping:
                p[f] = cell(f)
        try:
            for f in ("min", "max", "tolerance"):
                if f in mapping:
                    p[f] = _number(cell(f))
            if "range" in mapping:
                lo, hi = _range(cell("range"))
                p["min"] = p.get("min") if p.get("min") is not None else lo
                p["max"] = p.get("max") if p.get("max") is not None else hi
        except ValueError as exc:
            errors.append(f"row {n} ({p['name']}): {exc}")
            continue
        if p.get("min") is not None and p.get("max") is not None and p["min"] > p["max"]:
            errors.append(f"row {n} ({p['name']}): min is above max")
            continue
        if p.get("tolerance") is not None and p["tolerance"] < 0:
            errors.append(f"row {n} ({p['name']}): tolerance is negative")
            continue
        if "device_instance" in mapping:
            p["device_instance"] = _instance(cell("device_instance"))
            if p["device_instance"] is None and cell("device_instance").lower() not in _BLANKS:
                warnings.append(f"row {n} ({p['name']}): device instance {cell('device_instance')!r} was not understood")
        if {"address", "obj_type", "instance"} & set(mapping):
            found = None
            if cell("instance"):
                kind, inst = parse_type(cell("obj_type")), _instance(cell("instance"))
                found = (kind, inst) if kind and inst is not None else parse_address(cell("instance"))
            found = found or parse_address(cell("address")) or parse_address(cell("obj_type"))
            p["obj_type"], p["instance"] = found or (None, None)
            if found is None:
                written = " ".join(x for x in (cell("address"), cell("obj_type"), cell("instance")) if x)
                if cell("address"):
                    p["extra"][headers[mapping["address"]] or "Address"] = cell("address")  # keep notes such as "hardwired"
                warnings.append(f"row {n} ({p['name']}): no usable BACnet address" + (f" in {written!r}" if written else ""))
        name_key = (_key(controller), _key(p["name"]))
        if name_key in names:
            errors.append(f"row {n}: {controller} / {p['name']} is already on row {names[name_key]}")
            continue
        names[name_key] = n
        if format_address(p):
            addr_key = (_key(controller), p["obj_type"], p["instance"])
            if addr_key in addresses:
                warnings.append(f"row {n} ({p['name']}): {format_address(p)} is also on row {addresses[addr_key]}")
            addresses.setdefault(addr_key, n)
        points.append(p)

    if filled:
        warnings.append(f"{filled} row(s) had no controller, so they use the one above")
    if skipped:
        warnings.append(f"{skipped} row(s) without a point name were skipped, such as headings")
    for ctrl, ids in sorted(controller_instances(points).items()):
        if len(ids) > 1:
            warnings.append(f"{ctrl} has more than one device instance: {', '.join(map(str, ids))}")
    return {"points": points, "errors": errors, "warnings": warnings}


def _instance(text: str) -> int | None:
    try:
        v = _number(text)
    except ValueError:
        return None
    return v if isinstance(v, int) and 0 <= v <= MAX_INSTANCE else None


def controller_instances(points: list[dict]) -> dict[str, list[int]]:
    """Device instances that the list gives for each controller."""
    out: dict[str, list[int]] = {}
    for p in points:
        ids = out.setdefault(p["controller"], [])
        if p.get("device_instance") is not None and p["device_instance"] not in ids:
            ids.append(p["device_instance"])
    return out


# --- Revising a list --------------------------------------------------------

def retest_reasons(before: dict, after: dict) -> list[str]:
    """Why a result recorded against `before` no longer proves `after`."""
    reasons = []
    if format_address(before) != format_address(after):
        reasons.append(f"address {format_address(before) or 'none'} to {format_address(after) or 'none'}")
    if unit_key(before.get("units")) != unit_key(after.get("units")):
        reasons.append(f"units {before.get('units') or 'none'} to {after.get('units') or 'none'}")
    if (before.get("min"), before.get("max")) != (after.get("min"), after.get("max")):
        reasons.append(f"range {_range_text(before)} to {_range_text(after)}")
    a, b = before.get("device_instance"), after.get("device_instance")
    if a is not None and b is not None and a != b:
        reasons.append(f"device instance {a} to {b}")
    elif _key(before["controller"]) != _key(after["controller"]) and (a is None or a != b):
        reasons.append(f"controller {before['controller']} to {after['controller']}")
    return reasons


def _range_text(p: dict) -> str:
    if p.get("min") is None and p.get("max") is None:
        return "none"
    return f"{'' if p.get('min') is None else p['min']}..{'' if p.get('max') is None else p['max']}"


def _match(existing: list[dict], incoming: list[dict]) -> dict[int, dict]:
    """Pair incoming rows with existing points, most certain evidence first."""
    def ident(p):
        return p.get("id") or None

    def by_name(p):
        return _key(p["controller"]), _key(p["name"])

    def by_address(p):
        return (_key(p["controller"]), format_address(p)) if format_address(p) else None

    def by_device_name(p):
        return (p["device_instance"], _key(p["name"])) if p.get("device_instance") is not None else None

    def by_device_address(p):
        return (p["device_instance"], format_address(p)) if p.get("device_instance") is not None and format_address(p) else None

    active = [p for p in existing if p.get("active", True)]
    removed = [p for p in existing if not p.get("active", True)]
    pairs: dict[int, dict] = {}
    used: set[str] = set()
    for pool, rules in ((active, (ident, by_name, by_device_name, by_address, by_device_address)), (removed, (ident, by_name))):
        for rule in rules:
            counts: dict = {}
            for i, p in enumerate(incoming):
                k = rule(p)
                if k is not None and i not in pairs:
                    counts.setdefault(k, []).append(i)
            for p in pool:
                k = rule(p)
                hits = counts.get(k, []) if k is not None and p["id"] not in used else []
                # Rows copied in a spreadsheet repeat the ID, so a repeated key proves nothing
                if len(hits) == 1 and hits[0] not in pairs:
                    pairs[hits[0]] = p
                    used.add(p["id"])
    return pairs


def plan_revision(
    existing: list[dict],
    incoming: list[dict],
    tested_ids: set[str],
    *,
    remove_unlisted_controllers: bool = False,
    retest_renamed: bool = False,
) -> dict:
    """Work out the new points list and what changes, without applying anything.

    Points missing from the incoming list are removed only on controllers it covers,
    so importing one controller's list leaves the others alone.
    """
    pairs = _match(existing, incoming)
    matched = {p["id"] for p in pairs.values()}
    listed = {_key(p["controller"]) for p in incoming}
    changes: list[dict] = []
    result: list[dict] = []
    for i, new in enumerate(incoming):
        old = pairs.get(i)
        if old is None:
            p = {**dict.fromkeys(EDITABLE_FIELDS), "units": "", "description": "", **new, "id": None, "active": True, "retest": ""}
            result.append(p)
            changes.append(_change("added", p))
            continue
        p = {**old, **{f: new[f] for f in EDITABLE_FIELDS if f in new}, "active": True}
        p["extra"] = {**(old.get("extra") or {}), **(new.get("extra") or {})}
        diffs = [
            {"field": COLUMNS[f][0], "before": old.get(f), "after": p.get(f)}
            for f in EDITABLE_FIELDS if (old.get(f) if old.get(f) != "" else None) != (p.get(f) if p.get(f) != "" else None)
        ]
        diffs += [
            {"field": h, "before": (old.get("extra") or {}).get(h), "after": v}
            for h, v in p["extra"].items() if ((old.get("extra") or {}).get(h) or "") != (v or "")
        ]
        reasons = retest_reasons(old, p)
        if retest_renamed and _key(old["name"]) != _key(p["name"]):
            reasons.append(f"name {old['name']} to {p['name']}")
        restored = not old.get("active", True)
        if restored:
            reasons.append("removed from the list, then added back")
        retest = bool(reasons) and p["id"] in tested_ids
        if retest:
            p["retest"] = "; ".join(x for x in (old.get("retest"), *reasons) if x)
        result.append(p)
        if diffs or restored:
            changes.append(_change("restored" if restored else "changed", p, diffs, "; ".join(reasons) if retest else ""))

    kept_controllers = []
    for old in existing:
        if old["id"] in matched:
            continue
        if not old.get("active", True):
            result.append(old)
        elif remove_unlisted_controllers or _key(old["controller"]) in listed:
            result.append({**old, "active": False})
            changes.append(_change("removed", old, tested=old["id"] in tested_ids))
        else:
            result.append(old)
            if old["controller"] not in kept_controllers:
                kept_controllers.append(old["controller"])

    order: dict[str, int] = {}
    for p in [*existing, *result]:
        order.setdefault(_key(p["controller"]), len(order))
    result.sort(key=lambda p: order[_key(p["controller"])])
    counts = {k: sum(c["kind"] == k for c in changes) for k in ("added", "changed", "removed", "restored")}
    counts["retest"] = sum(bool(c["retest"]) for c in changes)
    counts["unchanged"] = len(incoming) - counts["added"] - counts["changed"] - counts["restored"]
    return {"points": result, "changes": changes, "counts": counts, "kept_controllers": kept_controllers}


def _change(kind: str, p: dict, diffs: list[dict] | None = None, retest: str = "", tested: bool = False) -> dict:
    return {
        "kind": kind, "controller": p["controller"], "name": p["name"], "address": format_address(p),
        "diffs": diffs or [], "retest": retest, "tested": tested,
    }


def validate_edit(fields: dict) -> dict:
    """Check fields typed in the app, with the same rules as an imported row."""
    unknown = set(fields) - set(EDITABLE_FIELDS)
    if unknown:
        raise ValueError(f"unknown field: {', '.join(sorted(unknown))}")
    cols = list(fields)
    rows = [[COLUMNS[f][0] for f in cols], [str("" if fields[f] is None else fields[f]) for f in cols]]
    res = read_points(rows, 0, {f: i for i, f in enumerate(cols)})
    if not res["points"]:
        raise ValueError(res["errors"][0].split(": ", 1)[1] if res["errors"] else "enter a point name")
    point = res["points"][0]
    if any(str(fields.get(f) or "").strip() for f in ("obj_type", "instance")) and not format_address(point):
        raise ValueError("enter both an object type, such as AI, and an instance number")
    if str(fields.get("device_instance") or "").strip() and point.get("device_instance") is None:
        raise ValueError("the device instance must be a whole number")
    return point


def copy_controller(points: list[dict], source: str, targets: list[tuple[str, int | None]]) -> list[dict]:
    """Copy one controller's points to others, replacing its name inside point names."""
    template = [p for p in points if p.get("active", True) and _key(p["controller"]) == _key(source)]
    if not template:
        raise ValueError(f"{source} has no points to copy")
    taken = {_key(p["controller"]) for p in points if p.get("active", True)}
    # Not inside a longer name: VAV-1 must not match in VAV-10
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(_clean(source))}(?![A-Za-z0-9])", re.IGNORECASE)
    out = []
    for name, device_instance in targets:
        name = _clean(name)
        if not name:
            raise ValueError("a new controller has no name")
        if _key(name) in taken:
            raise ValueError(f"{name} already has points")
        taken.add(_key(name))
        for p in template:
            out.append({
                **{f: p.get(f) for f in EDITABLE_FIELDS}, "extra": dict(p.get("extra") or {}),
                "controller": name, "device_instance": device_instance,
                "name": pattern.sub(lambda _m, name=name: name, p["name"]),
                "description": pattern.sub(lambda _m, name=name: name, p.get("description") or ""),
            })
    return out


# --- Checkout ---------------------------------------------------------------

def point_status(point: dict, last_result: dict | None) -> str:
    if last_result is None:
        return "untested"
    return "retest" if point.get("retest") else str(last_result["outcome"])


def progress(points: list[dict]) -> dict:
    """Count points by status, overall and by controller. Each point needs a `status`."""
    def blank():
        return {"total": 0, "untested": 0, "pass": 0, "fail": 0, "na": 0, "retest": 0}

    total, by_controller = blank(), {}
    for p in points:
        for c in (total, by_controller.setdefault(p["controller"], blank())):
            c["total"] += 1
            c[p["status"]] += 1
    return {"total": total, "controllers": by_controller}


def check_reading(point: dict, live: object, measured: object = None) -> dict:
    """Compare a live value with the expected range and the tech's own measurement.

    `ok` is None when the list gives nothing to judge by, so the tech decides.
    """
    if isinstance(live, bool) or not isinstance(live, (int, float)) or not math.isfinite(live):
        return {"ok": None, "detail": ""}
    notes, ok = [], None
    lo, hi = point.get("min"), point.get("max")
    if (lo is not None and live < lo) or (hi is not None and live > hi):
        ok = False
        notes.append(f"{live:g} is outside the range {_range_text(point)}")
    value = _number(measured)
    if value is not None:
        diff = abs(live - value)
        tol = point.get("tolerance")
        notes.append(f"differs from your reading by {diff:.4g}" + (f" (tolerance {tol:g})" if tol is not None else ""))
        if tol is not None and ok is None:
            ok = diff <= tol + 1e-9
        elif tol is not None:
            ok = ok and diff <= tol + 1e-9
    return {"ok": ok, "detail": "; ".join(notes)}


def compare_with_device(points: list[dict], walked: dict) -> dict:
    """Compare one controller's list with the objects found on it."""
    objects = {(TYPE_LABELS[o["obj_type"]], o["instance"]): o for o in walked["objects"] if o["obj_type"] in TYPE_LABELS}
    by_name: dict[str, list[tuple]] = {}
    for addr, o in objects.items():
        if o.get("name"):
            by_name.setdefault(_key(o["name"]), []).append(addr)
    rows, seen = [], set()
    for p in points:
        addr = (p["obj_type"], p["instance"]) if format_address(p) else None
        obj = objects.get(addr)
        row = {"id": p["id"], "name": p["name"], "address": format_address(p)}
        elsewhere = [a for a in by_name.get(_key(p["name"]), []) if a != addr]
        suggestion = {"obj_type": elsewhere[0][0], "instance": elsewhere[0][1]} if len(elsewhere) == 1 else None
        seen.add(addr)
        if obj is None:
            detail = "not on the controller" if addr else "no address in the list"
            if not walked.get("complete", True):
                detail += ", but the controller was only partly read"
            rows.append({**row, "kind": "missing", "detail": detail, "suggest": suggestion})
            continue
        if obj.get("name") and _key(obj["name"]) != _key(p["name"]):
            rows.append({**row, "kind": "name", "detail": f"controller calls it {obj['name']}", "suggest": suggestion})
        if obj.get("unit_name") and unit_key(p.get("units")) != unit_key(obj["unit_name"]):
            rows.append({**row, "kind": "units", "suggest": None,
                         "detail": f"list has {p.get('units') or 'no units'}, controller has {obj['unit_name']}"})
    suggested = {(r["suggest"]["obj_type"], r["suggest"]["instance"]) for r in rows if r["suggest"]}
    for addr, o in objects.items():
        if addr not in seen and addr not in suggested:
            rows.append({
                "id": None, "kind": "extra", "name": o.get("name") or "", "address": f"{addr[0]}-{addr[1]}",
                "detail": "on the controller but not in the list", "suggest": None,
                "add": {"name": o.get("name") or f"{addr[0]}-{addr[1]}", "obj_type": addr[0], "instance": addr[1],
                        "units": o.get("unit_name") or ""},
            })
    return {
        "rows": rows, "matched": len({p["id"] for p in points} - {r["id"] for r in rows}),
        "complete": walked.get("complete", True), "warnings": walked.get("warnings") or [],
    }


# --- Writing lists ----------------------------------------------------------

class _Lines(list):
    write = list.append


def _csv(rows: list[list]) -> str:
    out = _Lines()
    csv.writer(out).writerows(rows)
    return "\ufeff" + "".join(out)  # Excel needs the mark to read UTF-8


def points_csv(points: list[dict]) -> str:
    """The list as CSV that can be edited in a spreadsheet and imported again."""
    extras = list(dict.fromkeys(h for p in points for h in (p.get("extra") or {})))
    rows = [[COLUMNS[f][0] for f in EXPORT_FIELDS] + extras]
    rows += [[p.get(f) for f in EXPORT_FIELDS] + [(p.get("extra") or {}).get(h, "") for h in extras] for p in points]
    return _csv(rows)


def results_csv(points: list[dict], results: list[dict]) -> str:
    """One row per point with its current status and latest result."""
    counts: dict[str, int] = {}
    for r in results:
        counts[r["point_id"]] = counts.get(r["point_id"], 0) + 1
    rows = [["Controller", "Point name", "Address", "Description", "Status", "Live value", "Measured", "Commanded",
             "Units", "Tested by", "Tested at", "Note", "Retest reason", "Times tested"]]
    for p in points:
        r = p.get("last") or {}
        rows.append([
            p["controller"], p["name"], format_address(p), p.get("description"), p["status"].upper(), r.get("value"),
            r.get("measured"), r.get("commanded"), p.get("units"), r.get("initials"), r.get("ts"), r.get("note"),
            p.get("retest"), counts.get(p["id"], 0),
        ])
    return _csv(rows)


def history_csv(results: list[dict]) -> str:
    """Every result ever recorded, with the point as it was when tested."""
    rows = [["Tested at", "Controller", "Point name", "Address", "Outcome", "Live value", "Measured", "Commanded",
             "Units", "Tested by", "Note"]]
    rows += [[
        r["ts"], r["controller"], r["name"], r["address"], r["outcome"].upper(), r.get("value"), r.get("measured"),
        r.get("commanded"), r.get("units"), r.get("initials"), r.get("note"),
    ] for r in results]
    return _csv(rows)


def template_csv() -> str:
    """Starter list for one VAV, to edit in a spreadsheet and then copy to other controllers."""
    rows = [
        ("Zone Temp", "Zone temperature sensor", "AI", 1, "degF", 40, 100, 1),
        ("Discharge Air Temp", "Discharge air temperature sensor", "AI", 2, "degF", 40, 140, 2),
        ("Airflow", "Primary airflow", "AI", 3, "cfm", 0, 2000, 50),
        ("Damper Command", "Damper actuator", "AO", 1, "%", 0, 100, None),
        ("Heating Valve", "Reheat valve", "AO", 2, "%", 0, 100, None),
        ("Occupancy", "Occupancy sensor", "BI", 1, "", None, None, None),
        ("Zone Setpoint", "Zone temperature setpoint", "AV", 1, "degF", 55, 85, None),
    ]
    return points_csv([{
        "controller": "VAV-1", "device_instance": 1001, "name": n, "description": d, "obj_type": t, "instance": i,
        "units": u, "min": lo, "max": hi, "tolerance": tol,
    } for n, d, t, i, u, lo, hi, tol in rows])
