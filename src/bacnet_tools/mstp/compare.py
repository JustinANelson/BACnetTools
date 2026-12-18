"""Side-by-side comparison of two analysis results (e.g. Siemens-only vs mixed-vendor trunk)."""

from __future__ import annotations

# (label, path into result dict, unit). For every metric here, lower is better.
METRICS = [
    ("Token rotation p50", ("token", "rotation_ms", "p50"), "ms"),
    ("Token rotation p95", ("token", "rotation_ms", "p95"), "ms"),
    ("Token rotation max", ("token", "rotation_ms", "max"), "ms"),
    ("Bus utilization", ("summary", "utilization_pct"), "%"),
    ("Protocol overhead (token+PFM)", ("summary", "protocol_overhead_pct"), "%"),
    ("CRC error rate", ("summary", "crc_error_pct"), "%"),
    ("Failed token passes", ("token", "failed_passes"), ""),
    ("Token retries", ("token", "token_retries"), ""),
    ("Ring changes", ("token", "ring_changes"), ""),
    ("Silences >= Tno_token", ("gaps", "silences_over_t_no_token"), ""),
    ("Unanswered PFM bus time", ("pfm", "unanswered_bus_time_pct"), "%"),
    ("Inter-frame gap p95", ("gaps", "inter_frame_ms", "p95"), "ms"),
]
GROUP_METRICS = [
    ("token turnaround p95", ("token_turnaround_ms", "p95"), "ms"),
    ("token hold p95", ("token_hold_ms", "p95"), "ms"),
    ("failed pass", ("failed_pass_pct",), "%"),
    ("postponed replies", ("postponed_pct",), "%"),
    ("no MS/TP reply", ("no_reply_pct",), "%"),
    ("reply latency p95", ("reply_latency_ms", "p95"), "ms"),
    ("app latency p95", ("app_latency_ms", "p95"), "ms"),
    ("app timeouts", ("app_unanswered_pct",), "%"),
]


def _get(d: dict, path: tuple):
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _delta(a, b) -> str:
    if a is None or b is None:
        return "n/a"
    d = b - a
    if d == 0:
        return "no change"
    if a and abs(100 * d / a) >= 0.5:
        return f"{d:+.3g} ({100 * d / a:+.0f}%)"
    return f"{d:+.3g}"


def compare(a: dict, b: dict) -> dict:
    """Return {'overall': [...rows...], 'groups': {group: [...rows...]}} where each row is
    (label, unit, a_value, b_value, delta_text)."""
    overall = [(lab, unit, _get(a, p), _get(b, p), _delta(_get(a, p), _get(b, p))) for lab, p, unit in METRICS]
    groups: dict[str, list] = {}
    for name in sorted(set(a.get("groups", {})) | set(b.get("groups", {}))):
        ga, gb = a.get("groups", {}).get(name, {}), b.get("groups", {}).get(name, {})
        groups[name] = [
            (lab, unit, _get(ga, p), _get(gb, p), _delta(_get(ga, p), _get(gb, p))) for lab, p, unit in GROUP_METRICS
        ]
    codes_a = {f["code"] for f in a.get("findings", [])}
    codes_b = {f["code"] for f in b.get("findings", [])}
    return {
        "a": a.get("label", "A"),
        "b": b.get("label", "B"),
        "overall": overall,
        "groups": groups,
        "findings_only_in_a": sorted(codes_a - codes_b),
        "findings_only_in_b": sorted(codes_b - codes_a),
    }


def render_compare(c: dict) -> str:
    def fmt(v):
        return "-" if v is None else f"{v:g}"

    def table(rows):
        out = [("metric", c["a"], c["b"], "change (B vs A)")]
        out += [(f"{lab} [{unit}]" if unit else lab, fmt(x), fmt(y), d) for lab, unit, x, y, d in rows]
        w = [max(len(r[i]) for r in out) for i in range(4)]
        return "\n".join("  ".join(v.ljust(w[i]) for i, v in enumerate(r)).rstrip() for r in out)

    L = [f"=== Comparison: A={c['a']}  B={c['b']} ===", "", table(c["overall"])]
    for name, rows in c["groups"].items():
        L += ["", f"--- group: {name} ---", table(rows)]
    L += ["", "Findings only in A: " + (", ".join(c["findings_only_in_a"]) or "none"),
          "Findings only in B: " + (", ".join(c["findings_only_in_b"]) or "none")]
    return "\n".join(L) + "\n"
