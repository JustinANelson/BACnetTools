"""Siemens APOGEE P2 (BLN/ALN Ethernet) traffic analysis (pure domain module).

Analyzes TCP/UDP traffic on well-known APOGEE P2 Ethernet ports (TCP 5033/5034/5400/5441/5442,
UDP 8 multicast heartbeat) without fabricating proprietary payload field decodes.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Sequence

from .p1 import extract_ascii_hints

P2_TCP_PORTS = {
    5033: "P2-Transport-Primary",
    5034: "P2-Transport-Secondary",
    5400: "P2-SoftController",
    5441: "P2-Diag-5441",
    5442: "P2-Diag-5442",
}
P2_UDP_PORTS = {
    8: "P2-Multicast-Heartbeat",
}

TCP_FLAG_RST = 0x04
TCP_FLAG_SYN = 0x02


@dataclass(frozen=True)
class P2Packet:
    ts_ns: int
    proto: str  # "tcp" | "udp"
    src_ip: str
    src_port: int
    dst_ip: str
    dst_port: int
    tcp_flags: int
    payload: bytes


def analyze_p2_packets(packets: Sequence[P2Packet], label: str = "") -> dict:
    if not packets:
        return {
            "protocol": "siemens-p2",
            "label": label,
            "summary": {
                "packets": 0, "tcp_packets": 0, "udp_packets": 0,
                "duration_s": 0.0, "packets_per_s": 0.0, "kbps": 0.0,
                "endpoints": 0, "conversations": 0, "tcp_resets": 0,
            },
            "ports": {},
            "conversations": [],
            "endpoints": {},
            "ascii_hints": [],
            "findings": [],
        }

    ordered = sorted(packets, key=lambda p: p.ts_ns)
    t0 = ordered[0].ts_ns
    t_end = ordered[-1].ts_ns
    dur_s = max((t_end - t0) / 1e9, 0.0)

    port_counts: Counter[str] = Counter()
    ep_stats: dict[str, dict] = defaultdict(lambda: {"tx_packets": 0, "rx_packets": 0, "tx_bytes": 0, "resets": 0})
    convs: dict[tuple[str, str, int, str, int], dict] = {}
    ascii_seen: list[str] = []
    seen_set: set[str] = set()

    tcp_cnt = udp_cnt = rst_cnt = total_bytes = 0
    heartbeat_cnt = 0

    for p in ordered:
        plen = len(p.payload)
        total_bytes += plen
        if p.proto == "tcp":
            tcp_cnt += 1
            if p.tcp_flags & TCP_FLAG_RST:
                rst_cnt += 1
                ep_stats[p.src_ip]["resets"] += 1
            for port in (p.src_port, p.dst_port):
                if port in P2_TCP_PORTS:
                    port_counts[f"TCP/{port} ({P2_TCP_PORTS[port]})"] += 1
        else:
            udp_cnt += 1
            for port in (p.src_port, p.dst_port):
                if port in P2_UDP_PORTS:
                    port_counts[f"UDP/{port} ({P2_UDP_PORTS[port]})"] += 1
                    heartbeat_cnt += 1

        ep_stats[p.src_ip]["tx_packets"] += 1
        ep_stats[p.src_ip]["tx_bytes"] += plen
        ep_stats[p.dst_ip]["rx_packets"] += 1

        key = (p.proto, p.src_ip, p.src_port, p.dst_ip, p.dst_port)
        c = convs.setdefault(key, {
            "proto": p.proto, "src": f"{p.src_ip}:{p.src_port}", "dst": f"{p.dst_ip}:{p.dst_port}",
            "packets": 0, "bytes": 0, "resets": 0,
        })
        c["packets"] += 1
        c["bytes"] += plen
        if p.proto == "tcp" and (p.tcp_flags & TCP_FLAG_RST):
            c["resets"] += 1

        if p.payload:
            for h in extract_ascii_hints(p.payload):
                if h not in seen_set and len(ascii_seen) < 30:
                    seen_set.add(h)
                    ascii_seen.append(h)

    findings: list[dict] = []
    if rst_cnt:
        sev = "warn" if rst_cnt >= 3 else "info"
        findings.append({
            "severity": sev,
            "code": "tcp-resets",
            "message": f"{rst_cnt} TCP RST packets observed on P2 ports (possible panel/workstation disconnect or firewall reset).",
            "nodes": sorted(ip for ip, st in ep_stats.items() if st["resets"] > 0),
        })
    if heartbeat_cnt:
        findings.append({
            "severity": "info",
            "code": "p2-multicast-heartbeat",
            "message": f"{heartbeat_cnt} UDP/8 APOGEE liveness heartbeat packets observed.",
            "nodes": [],
        })

    pkt_cnt = len(ordered)
    pps = round(pkt_cnt / dur_s, 2) if dur_s > 0 else 0.0
    kbps = round((total_bytes * 8 / 1000.0) / dur_s, 2) if dur_s > 0 else 0.0

    return {
        "protocol": "siemens-p2",
        "label": label,
        "summary": {
            "packets": pkt_cnt,
            "tcp_packets": tcp_cnt,
            "udp_packets": udp_cnt,
            "duration_s": round(dur_s, 3),
            "packets_per_s": pps,
            "kbps": kbps,
            "endpoints": len(ep_stats),
            "conversations": len(convs),
            "tcp_resets": rst_cnt,
        },
        "ports": dict(port_counts.most_common()),
        "conversations": sorted(convs.values(), key=lambda c: -c["packets"])[:25],
        "endpoints": {ip: dict(st) for ip, st in sorted(ep_stats.items())},
        "ascii_hints": ascii_seen,
        "findings": findings,
    }


def render_p2_text(r: dict) -> str:
    s = r["summary"]
    lines = [
        f"=== Siemens P2 (BLN/ALN) Analysis: {r.get('label') or 'capture'} ===",
        f"Packets: {s['packets']} (TCP: {s['tcp_packets']}, UDP: {s['udp_packets']})  "
        f"Duration: {s['duration_s']}s  Rate: {s['packets_per_s']} pkt/s ({s['kbps']} kbps)",
        f"Endpoints: {s['endpoints']}  Conversations: {s['conversations']}  TCP Resets: {s['tcp_resets']}",
    ]
    if r["ports"]:
        lines.append("\n--- P2 ports ---")
        for k, v in r["ports"].items():
            lines.append(f"  {k:<32} {v}")
    if r["conversations"]:
        lines.append("\n--- top conversations ---")
        for c in r["conversations"][:10]:
            lines.append(f"  {c['proto'].upper():<4} {c['src']:<21} -> {c['dst']:<21} pkts={c['packets']} bytes={c['bytes']} rst={c['resets']}")
    if r["ascii_hints"]:
        lines.append(f"\nASCII hints: {', '.join(r['ascii_hints'][:12])}")
    lines.append("\n--- findings ---")
    if not r["findings"]:
        lines.append("  (none)")
    else:
        for f in r["findings"]:
            lines.append(f"  [{f['severity'].upper()}] {f['code']}: {f['message']}")
    return "\n".join(lines) + "\n"
