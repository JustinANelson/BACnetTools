"""Pure controller setpoint snapshot comparison and formatting (domain module)."""

from __future__ import annotations

DIFF_FIELDS = ("present_value", "relinquish_default", "out_of_service", "active_priority")


def diff_snapshots(before: dict, after: dict) -> list[dict]:
    """Compare two controller snapshots and return sorted field-level changes."""
    map_a = {
        (int(p["obj_type"]), int(p["instance"])): p
        for p in (before.get("points") or [])
    }
    map_b = {
        (int(p["obj_type"]), int(p["instance"])): p
        for p in (after.get("points") or [])
    }
    changes: list[dict] = []
    for key in sorted(set(map_a) | set(map_b)):
        pa = map_a.get(key)
        pb = map_b.get(key)
        if pa is None:
            changes.append({
                "object": f"{pb.get('type_name', key[0])},{key[1]}",
                "name": pb.get("name") or "",
                "field": "added",
                "before": None,
                "after": pb.get("present_value"),
            })
            continue
        if pb is None:
            changes.append({
                "object": f"{pa.get('type_name', key[0])},{key[1]}",
                "name": pa.get("name") or "",
                "field": "removed",
                "before": pa.get("present_value"),
                "after": None,
            })
            continue
        obj_label = f"{pb.get('type_name') or pa.get('type_name') or key[0]},{key[1]}"
        name = pb.get("name") or pa.get("name") or ""
        for fld in DIFF_FIELDS:
            va = pa.get(fld)
            vb = pb.get(fld)
            if va != vb:
                changes.append({
                    "object": obj_label,
                    "name": name,
                    "field": fld,
                    "before": va,
                    "after": vb,
                })
    return changes


FIELD_TITLES = {
    "present_value": "Value", "relinquish_default": "Default when released", "out_of_service": "Out of service",
    "active_priority": "Priority in control", "added": "New point", "removed": "Point gone",
}
_READING_OBJECTS = frozenset({0, 1, 3, 4, 13, 14})  # inputs and outputs, whose values move by themselves


def is_setting(obj_type: int, change: dict) -> bool:
    """Whether a change is likely something a person did, rather than equipment running normally."""
    field = change["field"]
    if field == "present_value":
        return obj_type not in _READING_OBJECTS
    if field == "active_priority":  # programs command at 9 to 16; 1 to 8 is a manual or safety override
        return any(isinstance(v, int) and v <= 8 for v in (change["before"], change["after"]))
    return True


def compare_job_snapshots(before: dict[str, dict], after: dict[str, dict]) -> list[dict]:
    """Compare two sets of controller snapshots, keyed by controller name."""
    out = []
    for name in dict.fromkeys([*before, *after]):
        a, b = before.get(name), after.get(name)
        problems = [
            f"not in the {label} snapshot" if snap is None else f"could not be read for the {label} snapshot: {snap['error']}"
            for label, snap in (("before", a), ("after", b)) if snap is None or snap.get("error")
        ]
        row: dict = {"controller": name, "compared": not problems, "problems": problems, "settings": [], "readings": []}
        if a is not None and b is not None and not problems:
            row["problems"] = snapshot_warnings(a, b)
            types = {f"{p.get('type_name', p['obj_type'])},{p['instance']}": int(p["obj_type"]) for p in [*a["points"], *b["points"]]}
            for c in diff_snapshots(a, b):
                kind = "settings" if is_setting(types[c["object"]], c) else "readings"
                row[kind].append({**c, "what": FIELD_TITLES[c["field"]]})
        out.append(row)
    return out


def snapshot_warnings(before: dict, after: dict) -> list[str]:
    """Explain why a diff may be misleading: points missing from a partial snapshot look added or removed."""
    return [
        f"{label} snapshot is incomplete: {'; '.join(snap.get('warnings') or ['some points were not read'])}"
        for label, snap in (("before", before), ("after", after))
        if snap.get("complete") is False
    ]


def render_diff_text(changes: list[dict], before_label: str = "before", after_label: str = "after") -> str:
    if not changes:
        return f"No differences between {before_label} and {after_label}.\n"
    lines = [f"=== Snapshot Diff: {before_label} -> {after_label} ({len(changes)} change(s)) ==="]
    for c in changes:
        lines.append(
            f"  {c['object']:<20} {c['name']:<24} {c['field']:<18} {c['before']!r} -> {c['after']!r}"
        )
    return "\n".join(lines) + "\n"
