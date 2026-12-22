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
