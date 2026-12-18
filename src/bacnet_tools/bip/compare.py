"""Compare two BACnet/IP analysis results (pure)."""

from __future__ import annotations


def _delta(a, b):
    if a is None or b is None:
        return None
    return round(b - a, 3)


def compare_bip(a: dict, b: dict) -> dict:
    sa, sb = a["summary"], b["summary"]
    ta, tb = a["traffic"], b["traffic"]
    ba, bb = a["bvlc"], b["bvlc"]

    rows = [
        ("Packets/s", sa["packets_per_s"], sb["packets_per_s"]),
        ("Throughput kbps", sa["kbps"], sb["kbps"]),
        ("Broadcast %", sa["broadcast_pct"], sb["broadcast_pct"]),
        ("App latency p50 ms", ta["app_latency_ms"]["p50"], tb["app_latency_ms"]["p50"]),
        ("App latency p95 ms", ta["app_latency_ms"]["p95"], tb["app_latency_ms"]["p95"]),
        ("Unanswered requests", ta["unanswered_requests"], tb["unanswered_requests"]),
        ("Errors/Rejects/Aborts", ta["errors"] + ta["rejects"] + ta["aborts"],
         tb["errors"] + tb["rejects"] + tb["aborts"]),
        ("BVLC NAKs", len(ba["bvlc_naks"]), len(bb["bvlc_naks"])),
        ("Malformed BVLC", sa["malformed_bvlc"], sb["malformed_bvlc"]),
    ]

    groups_cmp = {}
    for gname in sorted(set(a["groups"]) | set(b["groups"])):
        ga = a["groups"].get(gname, {})
        gb = b["groups"].get(gname, {})
        groups_cmp[gname] = {
            "a_latency_p95": (ga.get("app_latency_ms") or {}).get("p95"),
            "b_latency_p95": (gb.get("app_latency_ms") or {}).get("p95"),
            "a_errors": ga.get("errors"),
            "b_errors": gb.get("errors"),
            "a_unanswered_pct": ga.get("unanswered_pct"),
            "b_unanswered_pct": gb.get("unanswered_pct"),
        }

    codes_a = {f["code"] for f in a["findings"]}
    codes_b = {f["code"] for f in b["findings"]}

    return {
        "protocol": "bacnet-ip",
        "a": a.get("label") or "A",
        "b": b.get("label") or "B",
        "overall": [(name, va, vb, _delta(va, vb)) for name, va, vb in rows],
        "groups": groups_cmp,
        "findings_only_in_a": sorted(codes_a - codes_b),
        "findings_only_in_b": sorted(codes_b - codes_a),
    }


def render_bip_compare(diff: dict) -> str:
    lines = [f"=== BACnet/IP Comparison: {diff['a']} vs {diff['b']} ==="]
    lines.append(f"{'Metric':<26} {'A':>10} {'B':>10} {'Delta':>10}")
    lines.append("-" * 60)
    for name, va, vb, d in diff["overall"]:
        sa = "-" if va is None else str(va)
        sb = "-" if vb is None else str(vb)
        sd = "-" if d is None else f"{d:+}"
        lines.append(f"{name:<26} {sa:>10} {sb:>10} {sd:>10}")
    if diff["groups"]:
        lines.append("\n--- groups ---")
        for gname, g in diff["groups"].items():
            lines.append(
                f"  group: {gname:<20} p95_ms={g['a_latency_p95']} -> {g['b_latency_p95']}  "
                f"err={g['a_errors']} -> {g['b_errors']}  "
                f"unans%={g['a_unanswered_pct']} -> {g['b_unanswered_pct']}"
            )
    if diff["findings_only_in_a"]:
        lines.append("\nResolved in B: " + ", ".join(diff["findings_only_in_a"]))
    if diff["findings_only_in_b"]:
        lines.append("New in B:      " + ", ".join(diff["findings_only_in_b"]))
    return "\n".join(lines) + "\n"
