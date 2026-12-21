"""Pure, deterministic BACnet/IP traffic analysis.

analyze_bip(packets, cfg) -> dict with summary, bvlc, traffic, endpoints, devices,
groups, timeline, and findings.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from .. import bacnet
from .bvlc import (
    BVLC_NAMES,
    BVLC_RESULT,
    DISTRIBUTE_BROADCAST_TO_NETWORK,
    FORWARDED_NPDU,
    ORIGINAL_BROADCAST_NPDU,
    ORIGINAL_UNICAST_NPDU,
    REGISTER_FOREIGN_DEVICE,
    BipPacket,
)

NS_MS = 1_000_000


def summarize(values: Sequence[float]) -> dict:
    if not values:
        return {"n": 0, "min": None, "mean": None, "p50": None, "p95": None, "max": None}
    s = sorted(values)
    n = len(s)
    return {
        "n": n,
        "min": round(s[0], 3),
        "mean": round(sum(s) / n, 3),
        "p50": round(s[math.ceil(0.50 * n) - 1], 3),
        "p95": round(s[math.ceil(0.95 * n) - 1], 3),
        "max": round(s[-1], 3),
    }


def _ratio(num: int, den: int) -> float:
    return num / den if den else 0.0


@dataclass
class BipAnalysisConfig:
    groups: Mapping[str, str] = field(default_factory=dict)
    vendor_names: Mapping[int, str] = field(default_factory=dict)
    slow_response_ms: float = 250.0
    broadcast_storm_pps: float = 20.0
    unanswered_timeout_s: float = 3.0
    timeline_bucket_s: float = 1.0


@dataclass
class _Endpoint:
    ip: str
    packets_tx: int = 0
    packets_rx: int = 0
    broadcasts_tx: int = 0
    requests: int = 0
    responses: int = 0
    errors: int = 0
    unanswered: int = 0
    app_ms: list[float] = field(default_factory=list)
    services: Counter[str] = field(default_factory=Counter)


def analyze_bip(
    packets: Sequence[BipPacket],
    cfg: BipAnalysisConfig | None = None,
    label: str = "",
) -> dict:
    cfg = cfg or BipAnalysisConfig()
    vendors = {**bacnet.VENDOR_NAMES, **cfg.vendor_names}

    if not packets:
        return {
            "protocol": "bacnet-ip",
            "label": label,
            "summary": {
                "packets": 0, "duration_s": 0.0, "packets_per_s": 0.0, "kbps": 0.0,
                "malformed_bvlc": 0, "endpoints": 0, "devices": 0, "ports": [], "broadcast_pct": 0.0,
            },
            "bvlc": {
                "functions": {}, "broadcast_packets": 0, "unicast_packets": 0,
                "forwarded_packets": 0, "bvlc_naks": 0, "bbmds": [],
                "foreign_device_registrations": 0,
            },
            "traffic": {
                "services": {}, "confirmed_requests": 0, "matched_responses": 0,
                "unanswered_requests": 0, "errors": 0, "rejects": 0, "aborts": 0,
                "app_latency_ms": summarize([]), "by_service_latency_ms": {},
            },
            "endpoints": {},
            "devices": {},
            "groups": {},
            "timeline": [],
            "findings": [],
        }

    ordered = sorted(packets, key=lambda p: p.ts_ns)
    t0 = ordered[0].ts_ns
    t_end = ordered[-1].ts_ns
    dur_s = max((t_end - t0) / 1e9, 0.0)

    endpoints: dict[str, _Endpoint] = {}

    def ep(ip: str) -> _Endpoint:
        if ip not in endpoints:
            endpoints[ip] = _Endpoint(ip)
        return endpoints[ip]

    fn_counts: Counter[str] = Counter()
    service_counts: Counter[str] = Counter()
    ports: set[int] = set()
    bbmds: set[str] = set()
    bvlc_naks: list[dict] = []
    malformed = 0
    total_bytes = 0
    broadcast_pkts = 0
    unicast_pkts = 0
    forwarded_pkts = 0
    fdr_count = 0

    # (src_ip, dst_ip, invoke_id) -> (ts_ns, service_name)
    open_reqs: dict[tuple[str, str, int | None], tuple[int, str]] = {}
    all_app_ms: list[float] = []
    by_svc_ms: dict[str, list[float]] = defaultdict(list)
    confirmed_reqs = 0
    matched_resps = 0
    err_cnt = rej_cnt = abt_cnt = 0

    # device inventory: instance -> list of info dicts with source ip/port
    inv_by_instance: dict[int, list[dict]] = defaultdict(list)
    ip_device_meta: dict[str, tuple[int, int]] = {}  # ip -> (instance, vendor_id)
    who_is_by_ip: Counter[str] = Counter()

    bucket_ns = max(1, int(cfg.timeline_bucket_s * 1e9))
    buckets: dict[int, dict] = {}

    def bucket(ts: int) -> dict:
        idx = (ts - t0) // bucket_ns
        if idx not in buckets:
            buckets[idx] = {"packets": 0, "broadcasts": 0, "errors": 0, "bytes": 0}
        return buckets[idx]

    for p in ordered:
        total_bytes += len(p.raw)
        ports.add(p.src_port)
        ports.add(p.dst_port)
        fn_name = BVLC_NAMES.get(p.bvlc_function, f"BVLC-0x{p.bvlc_function:02x}")
        fn_counts[fn_name] += 1

        src = p.effective_ip
        se = ep(src)
        se.packets_tx += 1
        if p.bvlc_function == ORIGINAL_UNICAST_NPDU:
            ep(p.dst_ip).packets_rx += 1
            unicast_pkts += 1
        if p.is_broadcast:
            broadcast_pkts += 1
            se.broadcasts_tx += 1
        if p.bvlc_function == FORWARDED_NPDU:
            forwarded_pkts += 1
            bbmds.add(p.src_ip)
        elif p.bvlc_function == REGISTER_FOREIGN_DEVICE:
            fdr_count += 1
        elif p.bvlc_function == BVLC_RESULT and p.bvlc_detail:
            bbmds.add(p.src_ip)
            rc = p.bvlc_detail.get("result_code", 0)
            if rc != 0:
                bvlc_naks.append({
                    "t_s": round((p.ts_ns - t0) / 1e9, 3),
                    "bbmd": p.src_ip,
                    "dst": p.dst_ip,
                    "code": rc,
                    "name": p.bvlc_detail.get("result_name", f"0x{rc:04x}"),
                })

        b = bucket(p.ts_ns)
        b["packets"] += 1
        b["bytes"] += len(p.raw)
        if p.is_broadcast:
            b["broadcasts"] += 1

        if not p.bvlc_ok:
            malformed += 1
            b["errors"] += 1
            continue

        if not p.npdu:
            continue

        npdu = bacnet.parse_npdu(p.npdu)
        if npdu is None or npdu.network_message is not None:
            continue
        apdu = bacnet.parse_apdu(npdu.payload)
        if apdu is None:
            continue

        if apdu.pdu_type == bacnet.PDU_CONFIRMED:
            confirmed_reqs += 1
            svc = apdu.service_name
            service_counts[svc] += 1
            se.services[svc] += 1
            if not p.is_broadcast:
                ep(p.dst_ip).requests += 1
                open_reqs[(src, p.dst_ip, apdu.invoke_id)] = (p.ts_ns, svc)
        elif apdu.pdu_type == bacnet.PDU_UNCONFIRMED:
            svc = apdu.service_name
            service_counts[svc] += 1
            se.services[svc] += 1
            if apdu.service == 8:  # Who-Is
                who_is_by_ip[src] += 1
            elif apdu.service == 0:  # I-Am
                info = bacnet.parse_i_am(apdu.body)
                if info:
                    inst = info["instance"]
                    vid = info["vendor_id"]
                    inv_by_instance[inst].append({
                        "instance": inst,
                        "ip": src,
                        "port": p.orig_port or p.src_port,
                        "vendor_id": vid,
                        "vendor": vendors.get(vid, f"vendor-{vid}"),
                        "max_apdu": info["max_apdu"],
                        "segmentation": info["segmentation"],
                        "snet": npdu.snet,
                        "sadr": npdu.sadr.hex() if npdu.sadr is not None else None,
                    })
                    if npdu.snet is None:
                        ip_device_meta[src] = (inst, vid)
        elif apdu.pdu_type in bacnet.RESPONSE_PDUS:
            se.responses += 1
            if apdu.pdu_type == bacnet.PDU_ERROR:
                err_cnt += 1
                se.errors += 1
                b["errors"] += 1
            elif apdu.pdu_type == bacnet.PDU_REJECT:
                rej_cnt += 1
                se.errors += 1
                b["errors"] += 1
            elif apdu.pdu_type == bacnet.PDU_ABORT:
                abt_cnt += 1
                se.errors += 1
                b["errors"] += 1

            key = (p.dst_ip, src, apdu.invoke_id)
            if key in open_reqs:
                req_ts, svc = open_reqs.pop(key)
                dt_ms = max(0.0, (p.ts_ns - req_ts) / NS_MS)
                all_app_ms.append(dt_ms)
                by_svc_ms[svc].append(dt_ms)
                se.app_ms.append(dt_ms)
                matched_resps += 1

    # Remaining open requests
    for (_client_ip, server_ip, _iid), _val in open_reqs.items():
        ep(server_ip).unanswered += 1
    unanswered_total = len(open_reqs)

    def group_of(ip: str) -> str:
        if ip in cfg.groups:
            return cfg.groups[ip]
        if ip in ip_device_meta:
            vid = ip_device_meta[ip][1]
            return vendors.get(vid, f"vendor-{vid}")
        return "Unclassified"

    ep_out = {}
    for ip, e in sorted(endpoints.items()):
        meta = ip_device_meta.get(ip)
        vid = meta[1] if meta else None
        ep_out[ip] = {
            "ip": ip,
            "group": group_of(ip),
            "device_instance": meta[0] if meta else None,
            "vendor_id": vid,
            "vendor": vendors.get(vid, f"vendor-{vid}") if vid is not None else None,
            "packets_tx": e.packets_tx,
            "packets_rx": e.packets_rx,
            "broadcasts_tx": e.broadcasts_tx,
            "requests": e.requests,
            "responses": e.responses,
            "errors": e.errors,
            "unanswered": e.unanswered,
            "app_latency_ms": summarize(e.app_ms),
            "services_sent": dict(e.services.most_common()),
        }

    devices_out = {}
    duplicate_instances: list[int] = []
    for inst, infos in sorted(inv_by_instance.items()):
        sources = sorted({f"{i['ip']}:{i['port']}" for i in infos})
        if len(sources) > 1:
            duplicate_instances.append(inst)
        first = infos[0]
        devices_out[inst] = {
            "instance": inst,
            "ip": first["ip"],
            "port": first["port"],
            "vendor_id": first["vendor_id"],
            "vendor": first["vendor"],
            "max_apdu": first["max_apdu"],
            "segmentation": first["segmentation"],
            "snet": first["snet"],
            "sadr": first["sadr"],
            "sources": sources,
            "duplicate": len(sources) > 1,
        }

    by_group: dict[str, list[_Endpoint]] = defaultdict(list)
    for ip, e in endpoints.items():
        by_group[group_of(ip)].append(e)
    groups_out = {}
    for gname, members in sorted(by_group.items()):
        reqs = sum(m.requests for m in members)
        groups_out[gname] = {
            "endpoints": sorted(m.ip for m in members),
            "packets_tx": sum(m.packets_tx for m in members),
            "requests": reqs,
            "errors": sum(m.errors for m in members),
            "unanswered": sum(m.unanswered for m in members),
            "unanswered_pct": round(100 * _ratio(sum(m.unanswered for m in members), reqs), 2),
            "app_latency_ms": summarize([x for m in members for x in m.app_ms]),
        }

    timeline = [
        {
            "t_s": round(idx * cfg.timeline_bucket_s, 3),
            "packets": x["packets"],
            "broadcasts": x["broadcasts"],
            "errors": x["errors"],
            "bytes": x["bytes"],
        }
        for idx, x in sorted(buckets.items())
    ]

    pkt_count = len(ordered)
    pps = round(pkt_count / dur_s, 2) if dur_s > 0 else 0.0
    kbps = round((total_bytes * 8 / 1000.0) / dur_s, 2) if dur_s > 0 else 0.0
    bcast_pct = round(100.0 * _ratio(broadcast_pkts, pkt_count), 2)

    result = {
        "protocol": "bacnet-ip",
        "label": label,
        "summary": {
            "packets": pkt_count,
            "duration_s": round(dur_s, 3),
            "packets_per_s": pps,
            "kbps": kbps,
            "malformed_bvlc": malformed,
            "endpoints": len(endpoints),
            "devices": len(devices_out),
            "ports": sorted(ports),
            "broadcast_pct": bcast_pct,
        },
        "bvlc": {
            "functions": dict(fn_counts.most_common()),
            "broadcast_packets": broadcast_pkts,
            "unicast_packets": unicast_pkts,
            "forwarded_packets": forwarded_pkts,
            "bvlc_naks": bvlc_naks,
            "bbmds": sorted(bbmds),
            "foreign_device_registrations": fdr_count,
        },
        "traffic": {
            "services": dict(service_counts.most_common()),
            "who_is_by_ip": dict(who_is_by_ip.most_common()),
            "confirmed_requests": confirmed_reqs,
            "matched_responses": matched_resps,
            "unanswered_requests": unanswered_total,
            "errors": err_cnt,
            "rejects": rej_cnt,
            "aborts": abt_cnt,
            "app_latency_ms": summarize(all_app_ms),
            "by_service_latency_ms": {k: summarize(v) for k, v in sorted(by_svc_ms.items())},
        },
        "endpoints": ep_out,
        "devices": devices_out,
        "groups": groups_out,
        "timeline": timeline,
    }
    result["findings"] = _findings(result, duplicate_instances, cfg)
    return result


def _finding(sev: str, code: str, msg: str, nodes: Sequence[str] = ()) -> dict:
    return {"severity": sev, "code": code, "message": msg, "nodes": list(nodes)}


def _findings(r: dict, dup_instances: list[int], cfg: BipAnalysisConfig) -> list[dict]:
    out: list[dict] = []
    s = r["summary"]
    bvlc = r["bvlc"]
    tr = r["traffic"]

    for inst in dup_instances:
        srcs = r["devices"][inst]["sources"]
        out.append(_finding(
            "critical",
            "duplicate-device-instance",
            f"Device instance {inst} claimed by multiple endpoints: {', '.join(srcs)}.",
            srcs,
        ))

    if bvlc["bvlc_naks"]:
        naks = bvlc["bvlc_naks"]
        sev = "critical" if len(naks) >= 3 else "warn"
        out.append(_finding(
            sev,
            "bvlc-nak",
            f"{len(naks)} BVLC NAK responses observed (e.g. {naks[0]['name']} from {naks[0]['bbmd']}).",
            sorted({n["bbmd"] for n in naks}),
        ))

    if s["malformed_bvlc"]:
        out.append(_finding(
            "warn",
            "malformed-bvlc",
            f"{s['malformed_bvlc']} malformed BVLC packets failed length or structure validation.",
        ))

    dur = s["duration_s"]
    bcast_pps = bvlc["broadcast_packets"] / dur if dur > 0 else 0.0
    if bcast_pps >= cfg.broadcast_storm_pps or (s["packets"] >= 20 and s["broadcast_pct"] >= 60.0):
        sev = "critical" if bcast_pps >= cfg.broadcast_storm_pps * 2 else "warn"
        out.append(_finding(
            sev,
            "broadcast-storm",
            f"High broadcast rate: {bvlc['broadcast_packets']} broadcasts ({s['broadcast_pct']}%, {bcast_pps:.1f} pkt/s).",
        ))

    if tr["unanswered_requests"] >= 3 and _ratio(tr["unanswered_requests"], tr["confirmed_requests"]) >= 0.10:
        out.append(_finding(
            "warn",
            "unanswered-requests",
            f"{tr['unanswered_requests']}/{tr['confirmed_requests']} confirmed requests went unanswered.",
        ))

    bad_resps = tr["errors"] + tr["rejects"] + tr["aborts"]
    if bad_resps >= 3 and _ratio(bad_resps, tr["confirmed_requests"]) >= 0.05:
        out.append(_finding(
            "warn",
            "high-error-rate",
            f"{bad_resps} BACnet Error/Reject/Abort responses ({tr['errors']} err, {tr['rejects']} rej, {tr['aborts']} abt).",
        ))

    p95 = tr["app_latency_ms"]["p95"]
    if p95 is not None and p95 > cfg.slow_response_ms:
        out.append(_finding(
            "warn",
            "slow-responses",
            f"High application latency: p95={p95} ms (threshold {cfg.slow_response_ms:.0f} ms).",
        ))

    who_is_counts = tr.get("who_is_by_ip", {})
    if dur > 0:
        offenders = [
            (ip, cnt) for ip, cnt in who_is_counts.items()
            if cnt >= 20 and (cnt / dur) >= 1.0
        ]
        if offenders:
            top_ip, top_cnt = offenders[0]
            out.append(_finding(
                "warn",
                "who-is-storm",
                f"Excessive Who-Is broadcasts from {top_ip}: {top_cnt} requests ({top_cnt / dur:.1f}/s).",
                [ip for ip, _ in offenders],
            ))

    return out
