"""Text and CSV formatting for BACnet/IP analysis results and packet traces (pure)."""

from __future__ import annotations

import csv
import io
from typing import Sequence

from .bvlc import BVLC_NAMES, BipPacket


def _fmt_lat(stat: dict) -> str:
    if not stat or not stat.get("n"):
        return "-"
    return f"p50={stat['p50']}ms p95={stat['p95']}ms max={stat['max']}ms (n={stat['n']})"


def render_bip_text(r: dict) -> str:
    s = r["summary"]
    bvlc = r["bvlc"]
    tr = r["traffic"]
    lines = [
        f"=== BACnet/IP Analysis: {r.get('label') or 'capture'} ===",
        f"Packets: {s['packets']}  Duration: {s['duration_s']}s  Rate: {s['packets_per_s']} pkt/s ({s['kbps']} kbps)",
        f"Endpoints: {s['endpoints']}  Devices (I-Am): {s['devices']}  Ports: {s['ports']}  Broadcasts: {s['broadcast_pct']}%  Malformed BVLC: {s['malformed_bvlc']}",
        f"Confirmed requests: {tr['confirmed_requests']}  Matched: {tr['matched_responses']}  Unanswered: {tr['unanswered_requests']}  Errors/Rej/Abt: {tr['errors']}/{tr['rejects']}/{tr['aborts']}",
        f"App latency: {_fmt_lat(tr['app_latency_ms'])}",
    ]
    if bvlc["bbmds"] or bvlc["foreign_device_registrations"]:
        lines.append(f"BBMDs: {', '.join(bvlc['bbmds']) or '-'}  Forwarded: {bvlc['forwarded_packets']}  FDR: {bvlc['foreign_device_registrations']}  NAKs: {len(bvlc['bvlc_naks'])}")
    if bvlc["functions"]:
        lines.append("\n--- BVLC functions ---")
        for fn, cnt in bvlc["functions"].items():
            lines.append(f"  {fn:<32} {cnt}")
    if tr["services"]:
        lines.append("\n--- services ---")
        for svc, cnt in list(tr["services"].items())[:15]:
            lines.append(f"  {svc:<32} {cnt}")
    if r["devices"]:
        lines.append("\n--- devices ---")
        for inst, d in sorted(r["devices"].items(), key=lambda kv: int(kv[0])):
            dup = " [DUPLICATE]" if d["duplicate"] else ""
            lines.append(f"  Device,{inst:<7} {d['ip']}:{d['port']}  vendor={d['vendor']} ({d['vendor_id']}){dup}")
    if r["groups"]:
        lines.append("\n--- groups ---")
        for gname, g in r["groups"].items():
            lines.append(
                f"  {gname:<22} eps={len(g['endpoints'])} tx={g['packets_tx']} req={g['requests']} "
                f"err={g['errors']} unans={g['unanswered']} ({g['unanswered_pct']}%) lat={_fmt_lat(g['app_latency_ms'])}"
            )
    lines.append("\n--- findings ---")
    if not r["findings"]:
        lines.append("  (none)")
    else:
        for f in r["findings"]:
            lines.append(f"  [{f['severity'].upper()}] {f['code']}: {f['message']}")
    return "\n".join(lines) + "\n"


def bip_timeline_csv(r: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["t_s", "packets", "broadcasts", "errors", "bytes"])
    for row in r["timeline"]:
        w.writerow([row["t_s"], row["packets"], row["broadcasts"], row["errors"], row["bytes"]])
    return buf.getvalue()


def bip_packets_csv(packets: Sequence[BipPacket]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["ts_ns", "src_ip", "src_port", "dst_ip", "dst_port", "bvlc_function", "bvlc_ok", "orig_ip", "orig_port", "len"])
    for p in packets:
        w.writerow([
            p.ts_ns, p.src_ip, p.src_port, p.dst_ip, p.dst_port,
            BVLC_NAMES.get(p.bvlc_function, p.bvlc_function), p.bvlc_ok,
            p.orig_ip or "", p.orig_port or "", len(p.npdu),
        ])
    return buf.getvalue()


def device_objects_csv(walk_result: dict) -> str:
    """Export a walked device's object-list as CSV."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["device_instance", "device_name", "ip", "port", "obj_type", "type_name", "instance", "name", "present_value"])
    inst = walk_result.get("instance", "")
    dname = walk_result.get("name", "")
    ip = walk_result.get("ip", "")
    port = walk_result.get("port", "")
    for obj in walk_result.get("objects") or []:
        w.writerow([
            inst, dname, ip, port,
            obj.get("obj_type", ""), obj.get("type_name", ""), obj.get("instance", ""),
            obj.get("name", ""), obj.get("present_value", ""),
        ])
    return buf.getvalue()
