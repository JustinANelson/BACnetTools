"""Pure BACnet network topology builder, BBMD auditor, and Mermaid/SVG renderer.

Domain module: no I/O, no clocks, no randomness.
"""

from __future__ import annotations

import html
import ipaddress
from collections import defaultdict


def _subnet_of(ip: str, mask: str = "255.255.255.0") -> str:
    try:
        iface = ipaddress.IPv4Interface(f"{ip}/{mask}")
        return str(iface.network)
    except ValueError:
        parts = str(ip).split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
        return "unknown"


def audit_bbmds(bdt_map: dict[str, list[dict]]) -> list[dict]:
    """Audit BBMD BDT tables for asymmetry, duplicate subnet BBMDs, and missing self-entries."""
    findings: list[dict] = []
    if not bdt_map:
        return findings

    norm_tables: dict[str, set[tuple[str, int]]] = {}
    subnet_to_bbmds: dict[str, list[str]] = defaultdict(list)

    for bbmd_ip, entries in sorted(bdt_map.items()):
        peers: set[tuple[str, int]] = set()
        for e in entries:
            eip = str(e.get("ip", "")).strip()
            eport = int(e.get("port", 47808))
            if eip:
                peers.add((eip, eport))
        norm_tables[bbmd_ip] = peers
        if not any(eip == bbmd_ip for eip, _ in peers):
            findings.append({
                "severity": "warn",
                "code": "bbmd-missing-self",
                "message": f"BBMD {bbmd_ip} BDT does not include its own IP address.",
                "nodes": [bbmd_ip],
            })
        # Find mask for self if available
        self_mask = next(
            (str(e.get("mask", "255.255.255.0")) for e in entries if e.get("ip") == bbmd_ip),
            "255.255.255.0",
        )
        if self_mask == "255.255.255.255":
            self_mask = "255.255.255.0"
        subnet_to_bbmds[_subnet_of(bbmd_ip, self_mask)].append(bbmd_ip)

    for subnet, members in sorted(subnet_to_bbmds.items()):
        if len(members) > 1:
            findings.append({
                "severity": "critical",
                "code": "bbmd-duplicate-subnet",
                "message": f"Multiple BBMDs detected on subnet {subnet}: {', '.join(sorted(members))}. Risk of broadcast loops.",
                "nodes": sorted(members),
            })

    bbmd_ips = sorted(norm_tables)
    for a in bbmd_ips:
        for b in bbmd_ips:
            if a >= b:
                continue
            a_has_b = any(ip == b for ip, _ in norm_tables[a])
            b_has_a = any(ip == a for ip, _ in norm_tables[b])
            if a_has_b != b_has_a:
                missing_on = b if a_has_b else a
                missing_peer = a if a_has_b else b
                findings.append({
                    "severity": "warn",
                    "code": "bbmd-asymmetric-bdt",
                    "message": f"Asymmetric BDT: {missing_peer} lists {missing_on}, but {missing_on} does not list {missing_peer}.",
                    "nodes": [a, b],
                })
    return findings


def build_topology(
    routers: list[dict] | None = None,
    devices: list[dict] | None = None,
    bdt_map: dict[str, list[dict]] | None = None,
    analysis: dict | None = None,
) -> dict:
    """Build a normalized BACnet topology graph from discovery, router, BDT, and analysis data."""
    routers = list(routers or [])
    devices = list(devices or [])
    bdt_map = dict(bdt_map or {})

    subnets_set: set[str] = set()
    router_nodes: list[dict] = []
    bbmd_nodes: list[dict] = []
    device_nodes: list[dict] = []
    edges: list[dict] = []
    dnet_set: set[int] = set()

    seen_routers: dict[str, dict] = {}
    for r in routers:
        ip = str(r.get("ip", "")).strip()
        if not ip:
            continue
        nets = [int(n) for n in (r.get("networks") or [])]
        entry = seen_routers.setdefault(ip, {"ip": ip, "networks": []})
        for n in nets:
            if n not in entry["networks"]:
                entry["networks"].append(n)
            dnet_set.add(n)
        subnets_set.add(_subnet_of(ip))
    router_nodes = sorted(seen_routers.values(), key=lambda x: x["ip"])
    for r in router_nodes:
        r["networks"].sort()
        for n in r["networks"]:
            edges.append({"from": f"r:{r['ip']}", "to": f"net:{n}", "kind": "route"})

    # Add BBMDs from bdt_map and analysis
    bbmd_ips = set(bdt_map.keys())
    if analysis and analysis.get("protocol") == "bacnet-ip":
        bbmd_ips.update(analysis.get("bvlc", {}).get("bbmds", []))
    for bip in sorted(bbmd_ips):
        entries = bdt_map.get(bip, [])
        bbmd_nodes.append({"ip": bip, "bdt_count": len(entries)})
        subnets_set.add(_subnet_of(bip))
        for e in entries:
            peer_ip = str(e.get("ip", "")).strip()
            if peer_ip and peer_ip != bip:
                edges.append({"from": f"b:{bip}", "to": f"b:{peer_ip}", "kind": "bdt"})

    # Add devices from list or analysis
    if not devices and analysis and isinstance(analysis.get("devices"), dict):
        devices = list(analysis["devices"].values())
    for d in devices:
        inst = d.get("instance")
        ip = str(d.get("ip", "")).strip()
        snet = d.get("snet")
        sadr = d.get("sadr")
        vendor = d.get("vendor") or ""
        node = {
            "instance": inst,
            "ip": ip,
            "vendor": vendor,
            "snet": snet,
            "sadr": sadr,
        }
        device_nodes.append(node)
        if snet is not None:
            dnet_set.add(int(snet))
            edges.append({"from": f"net:{int(snet)}", "to": f"d:{inst}", "kind": "mstp"})
        elif ip:
            sn = _subnet_of(ip)
            subnets_set.add(sn)
            edges.append({"from": f"sub:{sn}", "to": f"d:{inst}", "kind": "ip"})

    # Connect routers to their IP subnets
    for r in router_nodes:
        sn = _subnet_of(r["ip"])
        edges.append({"from": f"sub:{sn}", "to": f"r:{r['ip']}", "kind": "ip"})

    findings = audit_bbmds(bdt_map)
    return {
        "subnets": sorted(subnets_set),
        "networks": sorted(dnet_set),
        "routers": router_nodes,
        "bbmds": bbmd_nodes,
        "devices": sorted(device_nodes, key=lambda d: (d.get("instance") or 0, d.get("ip") or "")),
        "edges": edges,
        "findings": findings,
    }


def render_topology_mermaid(topo: dict) -> str:
    """Render topology dict as a Mermaid flowchart string."""
    lines = ["flowchart LR"]

    def nid(raw: str) -> str:
        return "".join(ch if ch.isalnum() else "_" for ch in raw)

    for sn in topo.get("subnets", []):
        lines.append(f'    {nid("sub:" + sn)}["Subnet {sn}"]')
    for bip_info in topo.get("bbmds", []):
        ip = bip_info["ip"]
        lines.append(f'    {nid("b:" + ip)}["BBMD {ip}"]')
    for r in topo.get("routers", []):
        ip = r["ip"]
        lines.append(f'    {nid("r:" + ip)}["Router {ip}"]')
    for net in topo.get("networks", []):
        lines.append(f'    {nid(f"net:{net}")}["Network {net} (MS/TP)"]')
    for d in topo.get("devices", []):
        inst = d.get("instance")
        lbl = f"Dev {inst}"
        if d.get("sadr"):
            lbl += f" (MAC {d['sadr']})"
        elif d.get("ip"):
            lbl += f" ({d['ip']})"
        lines.append(f'    {nid(f"d:{inst}")}["{lbl}"]')

    seen_edges: set[tuple[str, str, str]] = set()
    for e in topo.get("edges", []):
        key = (e["from"], e["to"], e.get("kind", ""))
        if key in seen_edges:
            continue
        seen_edges.add(key)
        arrow = "-->|BDT|" if e.get("kind") == "bdt" else "-->"
        lines.append(f"    {nid(e['from'])} {arrow} {nid(e['to'])}")
    return "\n".join(lines) + "\n"


def render_topology_svg(topo: dict) -> str:
    """Render topology dict as a deterministic, self-contained inline SVG diagram."""
    # The page's colors, or plain light ones when the drawing is saved on its own
    ink, live, edge = "var(--ink,#1b1e1c)", "var(--live,#23566e)", "var(--edge,#868d86)"
    cols: list[tuple[str, list[tuple[str, str, str]]]] = [
        ("Subnets", [(f"sub:{s}", s, ink) for s in topo.get("subnets", [])]),
        ("BBMDs / Routers", (
            [(f"b:{b['ip']}", f"BBMD {b['ip']}", live) for b in topo.get("bbmds", [])]
            + [(f"r:{r['ip']}", f"Rtr {r['ip']}", live) for r in topo.get("routers", [])]
        )),
        ("Networks", [(f"net:{n}", f"NET {n}", edge) for n in topo.get("networks", [])]),
        ("Devices", [(f"d:{d['instance']}", f"Dev {d['instance']}", edge) for d in topo.get("devices", [])]),
    ]
    col_x = [24, 240, 470, 680]
    node_w, node_h, gap_y = 175, 34, 14
    max_rows = max((len(items) for _, items in cols), default=1)
    max_rows = max(max_rows, 1)
    width = 880
    height = max(180, 64 + max_rows * (node_h + gap_y))

    pos: dict[str, tuple[float, float]] = {}
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" height="{height}" role="img" aria-label="BACnet network topology">'
        '<rect width="100%" height="100%" fill="var(--panel-alt,#eceeea)"/>'
    ]

    for cidx, (title, items) in enumerate(cols):
        cx = col_x[cidx]
        parts.append(
            f'<text x="{cx}" y="26" fill="var(--mute,#565c57)" font-family="Bahnschrift,system-ui,sans-serif" '
            f'font-size="12" font-weight="600">{html.escape(title)}</text>'
        )
        for ridx, (key, label, color) in enumerate(items):
            y = 42 + ridx * (node_h + gap_y)
            pos[key] = (cx, y)
            parts.append(
                f'<rect x="{cx}" y="{y}" width="{node_w}" height="{node_h}" '
                f'fill="var(--panel,#fcfcfb)" stroke="{color}" stroke-width="1.5"/>'
                f'<text x="{cx + 10}" y="{y + 22}" fill="var(--ink,#1b1e1c)" '
                f'font-family="ui-monospace,monospace" font-size="11">{html.escape(label[:22])}</text>'
            )

    edge_lines: list[str] = []
    for e in topo.get("edges", []):
        p1 = pos.get(e["from"])
        p2 = pos.get(e["to"])
        if not p1 or not p2:
            continue
        x1, y1 = p1[0] + node_w, p1[1] + node_h / 2
        x2, y2 = p2[0], p2[1] + node_h / 2
        if p1[0] == p2[0]:
            x1 = x2 = p1[0] + node_w / 2
        stroke = "var(--live,#23566e)" if e.get("kind") == "bdt" else "var(--edge,#868d86)"
        dash = ' stroke-dasharray="4 3"' if e.get("kind") == "bdt" else ""
        edge_lines.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="1.2"{dash}/>')

    # Insert edges behind nodes (after background rect)
    parts[1:1] = edge_lines
    parts.append("</svg>")
    return "".join(parts)
