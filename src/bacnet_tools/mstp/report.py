"""Render analysis results as text, Markdown-ish tables, or CSV (pure formatting)."""

from __future__ import annotations

import csv
import io


def _s(stats: dict, key: str = "p95") -> str:
    return "-" if not stats.get("n") else f"{stats[key]:g}"


def _lat(stats: dict) -> str:
    if not stats.get("n"):
        return "-"
    return f"{stats['p50']:g}/{stats['p95']:g}/{stats['max']:g}"


def render_text(r: dict) -> str:
    if r.get("empty"):
        return f"{r.get('label') or 'capture'}: no MS/TP frames decoded.\n"
    s, tok, pfm = r["summary"], r["token"], r["pfm"]
    L: list[str] = []
    L.append(f"=== MS/TP capture analysis: {r.get('label') or '(unnamed)'} ===")
    L.append(
        f"{s['frames']} frames over {s['duration_s']} s ({s['frames_per_s']}/s) at assumed "
        f"{s['baud_assumed']} baud"
    )
    L.append(
        f"utilization {s['utilization_pct']}%   protocol overhead (token+PFM) "
        f"{s['protocol_overhead_pct']}% of bus time   CRC errors {s['header_crc_errors'] + s['data_crc_errors']}"
        f" ({s['crc_error_pct']}%)"
    )
    L.append("frame types: " + ", ".join(f"{k}={v}" for k, v in s["frame_types"].items()))
    L.append(f"masters seen ({s['master_count']}): {s['masters']}")
    rot = tok["rotation_ms"]
    L.append(
        f"token rotation ms (min/p50/p95/max): "
        + (f"{rot['min']:g}/{rot['p50']:g}/{rot['p95']:g}/{rot['max']:g}" if rot.get("n") else "n/a")
        + f"   failed passes {tok['failed_passes']}   retries {tok['token_retries']}   "
        f"ring changes {tok['ring_changes']}"
    )
    L.append(f"ring order (last seen): {tok['ring_order']}")
    L.append(
        f"PFM sent {pfm['sent']} (unanswered {pfm['unanswered']} = {pfm['unanswered_bus_time_pct']}% of bus time); "
        f"max polled address by node: {pfm['max_master_estimate']}"
    )
    g = r["gaps"]
    L.append(
        f"inter-frame gap ms p50/p95/max: {_lat(g['inter_frame_ms'])}   silences >= Tno_token: "
        f"{g['silences_over_t_no_token']}   timestamp overlaps: {g['timestamp_overlaps']}"
    )
    if r["traffic"]["broadcast_services"]:
        L.append(f"broadcasts: {r['traffic']['broadcast_services']}")

    L.append("")
    L.append("--- findings ---")
    if not r["findings"]:
        L.append("none")
    for f in r["findings"]:
        L.append(f"[{f['severity'].upper():8}] {f['code']}: {f['message']}")

    L.append("")
    L.append("--- groups (vendor / user-defined) ---")
    rows = [["group", "nodes", "tok-turn p95", "hold p95", "fail-pass%", "postponed%", "no-reply%",
             "reply p50/p95/max", "app p50/p95/max", "app-timeout%", "crc-from"]]
    for name, gr in r["groups"].items():
        rows.append([
            name, str(len(gr["nodes"])), _s(gr["token_turnaround_ms"]), _s(gr["token_hold_ms"]),
            f"{gr['failed_pass_pct']:g}", f"{gr['postponed_pct']:g}", f"{gr['no_reply_pct']:g}",
            _lat(gr["reply_latency_ms"]), _lat(gr["app_latency_ms"]), f"{gr['app_unanswered_pct']:g}",
            str(gr["data_crc_errors_sent"]),
        ])
    L.append(_table(rows))

    L.append("")
    L.append("--- nodes ---")
    rows = [["MAC", "group", "role", "frames", "tok-rx", "fail", "hold p95", "maxdata/turn",
             "der-rx", "postp", "noreply", "reply p50/p95/max", "app p50/p95/max", "devInst"]]
    for mac, n in r["nodes"].items():
        dev = n["device"]
        rows.append([
            str(mac), n["group"], n["role"][:6], str(n["frames_sent"]), str(n["tokens_received"]),
            str(n["failed_passes_to"]), _s(n["token_hold_ms"]), str(n["max_data_frames_per_turn"]),
            str(n["der_received"]), str(n["postponed_replies"]), str(n["no_reply"]),
            _lat(n["reply_latency_ms"]), _lat(n["app_latency_ms"]), str(dev["instance"]) if dev else "-",
        ])
    L.append(_table(rows))
    return "\n".join(L) + "\n"


def _table(rows: list[list[str]]) -> str:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows)


def timeline_csv(r: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["t_s", "frames", "utilization_pct", "errors", "rotation_mean_ms"])
    for row in r.get("timeline", []):
        w.writerow([row["t_s"], row["frames"], row["utilization_pct"], row["errors"],
                    "" if row["rotation_mean_ms"] is None else row["rotation_mean_ms"]])
    return buf.getvalue()


def frames_csv(frames) -> str:
    """Flat per-frame dump for spreadsheets / pandas."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["ts_ns", "type", "src", "dst", "length", "header_crc_ok", "data_crc_ok"])
    for f in frames:
        w.writerow([f.ts_ns, f.type_name, f.src, f.dst, f.length, int(f.header_crc_ok), int(f.data_crc_ok)])
    return buf.getvalue()
