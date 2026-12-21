"""Pure, deterministic MS/TP bus analysis.

Input: a time-ordered list of MstpFrame. Output: a JSON-friendly dict.

Everything here is derived from the frames and an AnalysisConfig; no clocks,
files or randomness. Heuristics are documented in docs/ANALYSIS_GUIDE.md.

Timing caveat: capture timestamps come from the host (USB serial latency, OS
scheduling), not from the wire. Treat sub-millisecond values as indicative and
compare captures taken with the *same* adapter and settings.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from .. import bacnet
from .frames import (
    BROADCAST,
    DATA_EXPECTING_REPLY,
    DATA_NOT_EXPECTING_REPLY,
    POLL_FOR_MASTER,
    REPLY_POSTPONED,
    REPLY_TO_POLL_FOR_MASTER,
    TEST_REQUEST,
    TEST_RESPONSE,
    TOKEN,
    MstpFrame,
    frame_type_name,
)

NS_MS = 1_000_000
DATA_TYPES = (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY, TEST_REQUEST, TEST_RESPONSE, REPLY_POSTPONED)


@dataclass(frozen=True)
class AnalysisConfig:
    baud: int = 38400
    ts_ref: str = "start"  # does the capture timestamp mark frame "start" or "end"?
    # MS/TP timing constants (ANSI/ASHRAE 135 clause 9)
    t_no_token_ms: float = 500.0
    t_reply_timeout_ms: float = 255.0
    # Heuristic thresholds for findings
    hold_warn_ms: float = 100.0
    rotation_warn_ms: float = 1000.0
    app_timeout_ms: float = 3000.0
    utilization_warn_pct: float = 50.0
    error_warn_pct: float = 0.1
    timeline_bucket_s: float = 10.0
    groups: Mapping[int, str] = field(default_factory=dict)  # MAC -> group name (explicit)
    vendor_names: Mapping[int, str] = field(default_factory=lambda: dict(bacnet.VENDOR_NAMES))


# --------------------------------------------------------------------------- helpers


def summarize(samples: Sequence[float]) -> dict:
    """Deterministic nearest-rank summary statistics."""
    if not samples:
        return {"n": 0}
    s = sorted(samples)
    n = len(s)

    def pct(p: float) -> float:
        return s[max(0, math.ceil(p / 100 * n) - 1)]

    return {
        "n": n,
        "min": round(s[0], 3),
        "mean": round(sum(s) / n, 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
        "max": round(s[-1], 3),
    }


def _ratio(a: float, b: float) -> float:
    return round(a / b, 4) if b else 0.0


@dataclass
class _Node:
    mac: int
    sent: Counter = field(default_factory=Counter)  # frame type -> count
    bytes_sent: int = 0
    wire_ns: int = 0
    tokens_received: int = 0  # token frames addressed here (incl. retries)
    tokens_sent: int = 0
    token_retries_to: int = 0
    failed_passes_to: int = 0
    garbled_after_token_to: int = 0
    hold_ms: list = field(default_factory=list)
    turnaround_ms: list = field(default_factory=list)
    data_frames_per_turn: list = field(default_factory=list)
    pfm_sent: int = 0
    pfm_hits: int = 0
    pfm_replies: int = 0
    der_received: int = 0
    immediate: int = 0
    postponed: int = 0
    no_reply: int = 0
    reply_ms: list = field(default_factory=list)
    app_ms: list = field(default_factory=list)
    app_requests: int = 0
    app_unanswered: int = 0
    max_master_seen: int = 0
    data_crc_errors_from: int = 0
    errors_after_token: int = 0
    services: Counter = field(default_factory=Counter)
    is_master: bool = False


@dataclass
class _Timed:
    f: MstpFrame
    start: int
    end: int


# --------------------------------------------------------------------------- core


def analyze(frames: Sequence[MstpFrame], cfg: AnalysisConfig | None = None, label: str = "") -> dict:
    cfg = cfg or AnalysisConfig()
    if not frames:
        return {"label": label, "empty": True, "findings": [], "summary": {"frames": 0}}

    timed = _time_frames(frames, cfg)
    nodes: dict[int, _Node] = {}

    def node(mac: int) -> _Node:
        if mac not in nodes:
            nodes[mac] = _Node(mac)
        return nodes[mac]

    t0, t_end = timed[0].start, max(t.end for t in timed)
    duration_ns = max(1, t_end - t0)

    type_counts: Counter = Counter()
    wire_total = 0
    overhead_wire = 0  # token + PFM + PFM reply
    bad_header = bad_data = 0
    holder: int | None = None  # estimated token holder
    pending_token: dict | None = None
    pending_pfm: dict | None = None
    pending_der: dict | None = None
    turns: dict[int, dict] = {}
    last_token_start: dict[int, int] = {}
    next_station: dict[int, int] = {}
    ring_changes: list[dict] = []
    rotation_ms: list[float] = []
    rotation_points: list[tuple[int, float]] = []
    unexpected_token_src = 0
    pfm_total = pfm_misses = 0
    pfm_idle_ns = 0  # bus time burnt by unanswered PFMs: frame + the wait that follows
    open_requests: dict[tuple, int] = {}
    inventory: dict[int, list[dict]] = defaultdict(list)
    broadcast_services: Counter = Counter()
    network_messages = 0
    ring_edges: Counter = Counter()
    error_points: list[int] = []

    for t in timed:
        f = t.f
        nbytes = f.wire_bytes
        wire = _wire_ns(nbytes, cfg.baud)
        wire_total += wire

        if not f.ok:
            if not f.header_crc_ok:
                bad_header += 1
            else:
                bad_data += 1
                node(f.src).data_crc_errors_from += 1
            error_points.append(t.start)
            if holder is not None:
                node(holder).errors_after_token += 1
            if pending_token is not None:
                pending_token["garbled"] = True
            continue

        src, dst, ty = f.src, f.dst, f.frame_type
        type_counts[ty] += 1
        n = node(src)
        n.sent[ty] += 1
        n.bytes_sent += nbytes
        n.wire_ns += wire
        if ty in (TOKEN, POLL_FOR_MASTER, REPLY_TO_POLL_FOR_MASTER):
            overhead_wire += wire

        # --- resolve what we were waiting for -------------------------------
        if pending_pfm is not None:
            if ty == REPLY_TO_POLL_FOR_MASTER and src == pending_pfm["dst"] and dst == pending_pfm["src"]:
                node(pending_pfm["src"]).pfm_hits += 1
            else:
                pfm_misses += 1
                pfm_idle_ns += pending_pfm["wire"] + max(0, t.start - pending_pfm["end"])
            pending_pfm = None

        if pending_der is not None:
            d = pending_der
            pending_der = None
            if src == d["dst"] and dst == d["src"]:
                server = node(d["dst"])
                server.der_received += 1
                server.reply_ms.append((t.start - d["end"]) / NS_MS)
                if ty == REPLY_POSTPONED:
                    server.postponed += 1
                else:
                    server.immediate += 1
            else:
                node(d["dst"]).der_received += 1
                node(d["dst"]).no_reply += 1

        if pending_token is not None:
            pt = pending_token
            if src == pt["dst"]:
                node(pt["dst"]).turnaround_ms.append((t.start - pt["end"]) / NS_MS)
                turns[src] = {"start": pt["end"], "data": 0}
                pending_token = None
            elif src == pt["src"] and ty == TOKEN and dst == pt["dst"]:
                node(pt["dst"]).token_retries_to += 1  # same token re-sent: replaced below
            elif src == pt["src"]:
                if pt.get("garbled"):
                    node(pt["dst"]).garbled_after_token_to += 1
                else:
                    node(pt["dst"]).failed_passes_to += 1
                    # The node left the ring: don't let its absence inflate a rotation sample.
                    last_token_start.pop(pt["dst"], None)
                pending_token = None
            else:
                unexpected_token_src += 1
                pending_token = None

        # --- per-type handling ----------------------------------------------
        if ty == TOKEN:
            n.is_master = True
            node(dst).is_master = True
            if src in turns:
                tr = turns.pop(src)
                n.hold_ms.append((t.start - tr["start"]) / NS_MS)
                n.data_frames_per_turn.append(tr["data"])
            n.tokens_sent += 1
            node(dst).tokens_received += 1
            ring_edges[(src, dst)] += 1
            if src in last_token_start:
                r = (t.start - last_token_start[src]) / NS_MS
                rotation_ms.append(r)
                rotation_points.append((t.start, r))
            last_token_start[src] = t.start
            prev_ns = next_station.get(src)
            if prev_ns is not None and prev_ns != dst:
                ring_changes.append({"t_s": _rel_s(t.start, t0), "node": src, "was": prev_ns, "now": dst})
            next_station[src] = dst
            pending_token = {"src": src, "dst": dst, "start": t.start, "end": t.end}
            holder = dst
        elif ty == POLL_FOR_MASTER:
            n.is_master = True
            n.pfm_sent += 1
            pfm_total += 1
            n.max_master_seen = max(n.max_master_seen, dst)
            pending_pfm = {"src": src, "dst": dst, "end": t.end, "wire": wire}
        elif ty == REPLY_TO_POLL_FOR_MASTER:
            n.pfm_replies += 1
            n.is_master = True
        elif ty in DATA_TYPES:
            if src in turns and ty in (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY):
                turns[src]["data"] += 1
            if ty == DATA_EXPECTING_REPLY and dst != BROADCAST:
                pending_der = {"src": src, "dst": dst, "end": t.end}
            if ty in (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY):
                network_messages += _handle_npdu(
                    t, n, open_requests, inventory, broadcast_services, node, cfg
                )

    if pending_der is not None:
        node(pending_der["dst"]).der_received += 1
        node(pending_der["dst"]).no_reply += 1
    pfm_misses += 1 if pending_pfm is not None else 0

    # Requests with no response (ignore those too recent to judge)
    for (client, server, _inv), end_ns in open_requests.items():
        if (t_end - end_ns) / NS_MS >= cfg.app_timeout_ms:
            node(server).app_unanswered += 1

    gaps = _gap_analysis(timed, cfg, t0)
    devices = _device_table(inventory, cfg)
    group_of = _group_resolver(cfg, devices)
    node_out = {mac: _node_dict(n, group_of(mac), devices.get(mac)) for mac, n in sorted(nodes.items())}
    groups = _group_stats(nodes, group_of)
    masters = sorted(m for m, n in nodes.items() if n.is_master)

    total_frames = len(timed)
    summary = {
        "frames": total_frames,
        "good_frames": sum(type_counts.values()),
        "duration_s": round(duration_ns / 1e9, 3),
        "frames_per_s": round(total_frames / (duration_ns / 1e9), 2),
        "baud_assumed": cfg.baud,
        "utilization_pct": round(100 * wire_total / duration_ns, 2),
        "protocol_overhead_pct": round(100 * overhead_wire / wire_total, 2) if wire_total else 0.0,
        "frame_types": {frame_type_name(k): v for k, v in sorted(type_counts.items())},
        "header_crc_errors": bad_header,
        "data_crc_errors": bad_data,
        "crc_error_pct": round(100 * (bad_header + bad_data) / total_frames, 4),
        "masters": masters,
        "master_count": len(masters),
        "unexpected_token_sources": unexpected_token_src,
        "network_layer_messages": network_messages,
    }
    token = {
        "rotation_ms": summarize(rotation_ms),
        "ring_changes": len(ring_changes),
        "ring_change_events": ring_changes[:50],
        "ring_order": _ring_order(next_station),
        "failed_passes": sum(n.failed_passes_to for n in nodes.values()),
        "token_retries": sum(n.token_retries_to for n in nodes.values()),
    }
    pfm = {
        "sent": pfm_total,
        "answered": pfm_total - pfm_misses,
        "unanswered": pfm_misses,
        "unanswered_pct_of_frames": round(100 * pfm_misses / total_frames, 2),
        "unanswered_bus_time_pct": round(100 * pfm_idle_ns / duration_ns, 2),
        "max_master_estimate": {m: n.max_master_seen for m, n in sorted(nodes.items()) if n.pfm_sent},
    }
    traffic = {
        "broadcast_services": dict(broadcast_services.most_common()),
        "wire_share_by_node_pct": {
            m: round(100 * n.wire_ns / wire_total, 2) for m, n in sorted(nodes.items()) if n.wire_ns
        },
        "services_by_node": {m: dict(n.services.most_common()) for m, n in sorted(nodes.items()) if n.services},
    }
    result = {
        "protocol": "mstp",
        "label": label,
        "config": {"baud": cfg.baud, "ts_ref": cfg.ts_ref},
        "summary": summary,
        "gaps": gaps,
        "token": token,
        "pfm": pfm,
        "traffic": traffic,
        "nodes": node_out,
        "devices": devices,
        "groups": groups,
        "timeline": _timeline(timed, cfg, t0, error_points, rotation_points),
    }
    result["findings"] = _findings(result, nodes, cfg)
    return result


# --------------------------------------------------------------------------- pieces


def _wire_ns(nbytes: int, baud: int) -> int:
    return nbytes * 10 * 1_000_000_000 // baud  # 8N1 = 10 bit times per byte


def _rel_s(ts: int, t0: int) -> float:
    return round((ts - t0) / 1e9, 3)


def _time_frames(frames: Sequence[MstpFrame], cfg: AnalysisConfig) -> list[_Timed]:
    out = []
    for f in frames:
        w = _wire_ns(f.wire_bytes, cfg.baud)
        if cfg.ts_ref == "end":
            out.append(_Timed(f, f.ts_ns - w, f.ts_ns))
        else:
            out.append(_Timed(f, f.ts_ns, f.ts_ns + w))
    return out


def _handle_npdu(t: _Timed, n: _Node, open_requests, inventory, broadcast_services, node, cfg) -> int:
    f = t.f
    npdu = bacnet.parse_npdu(f.data)
    if npdu is None:
        return 0
    if npdu.network_message is not None:
        return 1
    apdu = bacnet.parse_apdu(npdu.payload)
    if apdu is None:
        return 0
    if apdu.pdu_type == bacnet.PDU_CONFIRMED:
        n.services[apdu.service_name] += 1
        if f.dst != BROADCAST:
            open_requests[(f.src, f.dst, apdu.invoke_id)] = t.end
            node(f.dst).app_requests += 1
    elif apdu.pdu_type == bacnet.PDU_UNCONFIRMED:
        n.services[apdu.service_name] += 1
        if f.dst == BROADCAST:
            broadcast_services[apdu.service_name] += 1
        if apdu.service == 0:
            info = bacnet.parse_i_am(apdu.body)
            if info and npdu.snet is None:  # routed I-Ams describe devices behind a router
                inventory[f.src].append(info)
    elif apdu.pdu_type in bacnet.RESPONSE_PDUS:
        key = (f.dst, f.src, apdu.invoke_id)
        if key in open_requests:
            n.app_ms.append((t.start - open_requests.pop(key)) / NS_MS)
    return 0


def _gap_analysis(timed: list[_Timed], cfg: AnalysisConfig, t0: int) -> dict:
    gaps_ms: list[float] = []
    silences = []
    overlaps = 0
    for prev, cur in zip(timed, timed[1:]):
        g = (cur.start - prev.end) / NS_MS
        if g < 0:
            overlaps += 1
            g = 0.0
        gaps_ms.append(g)
        if g >= cfg.t_no_token_ms:
            silences.append({"t_s": _rel_s(prev.end, t0), "silence_ms": round(g, 1)})
    silences.sort(key=lambda s: -s["silence_ms"])
    return {
        "inter_frame_ms": summarize(gaps_ms),
        "timestamp_overlaps": overlaps,
        "silences_over_t_no_token": len(silences),
        "longest_silences": silences[:5],
    }


def _device_table(inventory: dict[int, list[dict]], cfg: AnalysisConfig) -> dict:
    out = {}
    for mac, infos in sorted(inventory.items()):
        instances = sorted({i["instance"] for i in infos})
        last = infos[-1]
        out[mac] = {
            "instance": last["instance"],
            "conflicting_instances": instances if len(instances) > 1 else [],
            "vendor_id": last["vendor_id"],
            "vendor": cfg.vendor_names.get(last["vendor_id"], f"vendor-{last['vendor_id']}"),
            "max_apdu": last["max_apdu"],
            "i_am_count": len(infos),
        }
    return out


def _group_resolver(cfg: AnalysisConfig, devices: dict):
    def group_of(mac: int) -> str:
        if mac in cfg.groups:
            return cfg.groups[mac]
        if mac in devices:
            return devices[mac]["vendor"]
        return "unknown"

    return group_of


def _node_dict(n: _Node, group: str, device: dict | None) -> dict:
    return {
        "role": "master" if n.is_master else "slave/other",
        "group": group,
        "device": device,
        "frames_sent": sum(n.sent.values()),
        "bytes_sent": n.bytes_sent,
        "tokens_received": n.tokens_received,
        "token_retries_to": n.token_retries_to,
        "failed_passes_to": n.failed_passes_to,
        "garbled_after_token_to": n.garbled_after_token_to,
        "token_turnaround_ms": summarize(n.turnaround_ms),
        "token_hold_ms": summarize(n.hold_ms),
        "max_data_frames_per_turn": max(n.data_frames_per_turn, default=0),
        "der_received": n.der_received,
        "immediate_replies": n.immediate,
        "postponed_replies": n.postponed,
        "no_reply": n.no_reply,
        "reply_latency_ms": summarize(n.reply_ms),
        "app_requests": n.app_requests,
        "app_latency_ms": summarize(n.app_ms),
        "app_unanswered": n.app_unanswered,
        "data_crc_errors_sent": n.data_crc_errors_from,
        "errors_after_token_to_this_node": n.errors_after_token,
        "pfm_sent": n.pfm_sent,
        "pfm_replies": n.pfm_replies,
        "services_sent": dict(n.services.most_common()),
    }


def _group_stats(nodes: dict[int, _Node], group_of) -> dict:
    by_group: dict[str, list[_Node]] = defaultdict(list)
    for mac, n in nodes.items():
        by_group[group_of(mac)].append(n)
    out = {}
    for name, members in sorted(by_group.items()):
        tok_rx = sum(m.tokens_received for m in members)
        der = sum(m.der_received for m in members)
        reqs = sum(m.app_requests for m in members)
        out[name] = {
            "nodes": sorted(m.mac for m in members),
            "masters": sum(1 for m in members if m.is_master),
            "frames_sent": sum(sum(m.sent.values()) for m in members),
            "tokens_received": tok_rx,
            "failed_pass_pct": round(100 * _ratio(sum(m.failed_passes_to for m in members), tok_rx), 2),
            "token_retry_pct": round(100 * _ratio(sum(m.token_retries_to for m in members), tok_rx), 2),
            "token_turnaround_ms": summarize([x for m in members for x in m.turnaround_ms]),
            "token_hold_ms": summarize([x for m in members for x in m.hold_ms]),
            "der_received": der,
            "postponed_pct": round(100 * _ratio(sum(m.postponed for m in members), der), 2),
            "no_reply_pct": round(100 * _ratio(sum(m.no_reply for m in members), der), 2),
            "reply_latency_ms": summarize([x for m in members for x in m.reply_ms]),
            "app_requests": reqs,
            "app_latency_ms": summarize([x for m in members for x in m.app_ms]),
            "app_unanswered_pct": round(100 * _ratio(sum(m.app_unanswered for m in members), reqs), 2),
            "data_crc_errors_sent": sum(m.data_crc_errors_from for m in members),
            "errors_after_token": sum(m.errors_after_token for m in members),
        }
    return out


def _ring_order(next_station: dict[int, int]) -> list[int]:
    """Follow last-seen next-station links from the lowest MAC; stops on repeat."""
    if not next_station:
        return []
    cur = min(next_station)
    order, seen = [], set()
    while cur in next_station and cur not in seen:
        seen.add(cur)
        order.append(cur)
        cur = next_station[cur]
    return order


def _timeline(timed, cfg, t0, error_points, rotation_points) -> list[dict]:
    bucket_ns = int(cfg.timeline_bucket_s * 1e9)
    buckets: dict[int, dict] = {}

    def b(ts: int) -> dict:
        i = (ts - t0) // bucket_ns
        if i not in buckets:
            buckets[i] = {"frames": 0, "wire_ns": 0, "errors": 0, "rot": []}
        return buckets[i]

    for t in timed:
        x = b(t.start)
        x["frames"] += 1
        x["wire_ns"] += _wire_ns(t.f.wire_bytes, cfg.baud)
    for ts in error_points:
        b(ts)["errors"] += 1
    for ts, r in rotation_points:
        b(ts)["rot"].append(r)
    return [
        {
            "t_s": round(i * cfg.timeline_bucket_s, 3),
            "frames": x["frames"],
            "utilization_pct": round(100 * x["wire_ns"] / bucket_ns, 2),
            "errors": x["errors"],
            "rotation_mean_ms": round(sum(x["rot"]) / len(x["rot"]), 3) if x["rot"] else None,
        }
        for i, x in sorted(buckets.items())
    ]


# --------------------------------------------------------------------------- findings


def _finding(sev: str, code: str, msg: str, nodes: Sequence[int] = ()) -> dict:
    return {"severity": sev, "code": code, "message": msg, "nodes": list(nodes)}


def _findings(r: dict, nodes: dict[int, _Node], cfg: AnalysisConfig) -> list[dict]:
    out: list[dict] = []
    s = r["summary"]
    total_err = s["header_crc_errors"] + s["data_crc_errors"]

    if total_err:
        pct = s["crc_error_pct"]
        sev = "critical" if pct >= 1.0 else "warn" if pct >= cfg.error_warn_pct else "info"
        out.append(_finding(sev, "crc-errors", f"{total_err} frames failed CRC ({pct}% of frames): "
                            f"{s['header_crc_errors']} header, {s['data_crc_errors']} data. "
                            "Suspect wiring/termination/biasing, baud mismatch, or a faulty transceiver."))
        for mac, n in sorted(nodes.items()):
            if total_err >= 5 and n.errors_after_token >= 3 and n.errors_after_token / total_err >= 0.5:
                out.append(_finding("warn", "errors-cluster-on-node",
                                    f"{n.errors_after_token}/{total_err} damaged frames occur while node {mac} "
                                    "holds the token - inspect that node's transceiver, wiring run and drop."
                                    , [mac]))
            if n.data_crc_errors_from >= 3 and n.data_crc_errors_from / total_err >= 0.5:
                out.append(_finding("warn", "data-crc-from-node",
                                    f"{n.data_crc_errors_from} data-CRC failures on frames from node {mac}.", [mac]))

    sil = r["gaps"]["silences_over_t_no_token"]
    if sil:
        sev = "critical" if sil >= 5 else "warn"
        worst = r["gaps"]["longest_silences"][0]["silence_ms"]
        out.append(_finding(sev, "token-loss", f"{sil} silences >= Tno_token ({cfg.t_no_token_ms:.0f} ms), longest "
                            f"{worst} ms: token lost and regenerated (or the bus/ capture stalled)."))

    if s["unexpected_token_sources"]:
        out.append(_finding("warn", "unexpected-token-source",
                            f"{s['unexpected_token_sources']} times a third node transmitted right after a token "
                            "pass. Possible duplicate token / split ring / hidden master."))

    for mac, n in sorted(nodes.items()):
        if n.tokens_received >= 3 and n.failed_passes_to / n.tokens_received >= 0.05:
            out.append(_finding("warn", "token-pass-failures",
                                f"Node {mac} failed to take the token {n.failed_passes_to}/{n.tokens_received} "
                                "times (no response before the sender retried/moved on): dropping off the bus, "
                                "slow to start, or marginal link.", [mac]))
        hold = summarize(n.hold_ms)
        if hold["n"] >= 5 and hold["p95"] > cfg.hold_warn_ms:
            out.append(_finding("warn", "long-token-hold",
                                f"Node {mac} holds the token p95 {hold['p95']} ms (max {hold['max']} ms) - "
                                "slow responder, high Max_Info_Frames, or a stalled turn.", [mac]))
        if n.der_received >= 10 and n.postponed / n.der_received >= 0.5:
            out.append(_finding("info", "reply-postponed-heavy",
                                f"Node {mac} answers {100 * n.postponed // n.der_received}% of requests with "
                                "Reply Postponed; its real latency is then bound to the token rotation time.", [mac]))
        if n.der_received >= 5 and n.no_reply / n.der_received >= 0.10:
            out.append(_finding("warn", "unanswered-requests",
                                f"Node {mac} gave no MS/TP reply to {n.no_reply}/{n.der_received} "
                                "data-expecting-reply frames.", [mac]))
        if n.app_requests >= 5 and n.app_unanswered / n.app_requests >= 0.10:
            out.append(_finding("warn", "app-timeouts",
                                f"Node {mac}: {n.app_unanswered}/{n.app_requests} confirmed requests never got an "
                                "APDU response.", [mac]))

    rot = r["token"]["rotation_ms"]
    if rot.get("n") and rot["p95"] > cfg.rotation_warn_ms:
        out.append(_finding("warn", "slow-token-rotation",
                            f"Token rotation p95 {rot['p95']} ms (max {rot['max']} ms) exceeds "
                            f"{cfg.rotation_warn_ms:.0f} ms - latency for every device on this trunk."))
    if r["token"]["ring_changes"] >= 3:
        out.append(_finding("warn", "ring-instability",
                            f"{r['token']['ring_changes']} changes in token next-station links: devices are "
                            "joining/leaving the ring."))

    pfm = r["pfm"]
    if pfm["unanswered_bus_time_pct"] >= 5.0:
        mm = pfm["max_master_estimate"]
        out.append(_finding("warn", "pfm-overhead",
                            f"Unanswered Poll-For-Master consumes {pfm['unanswered_bus_time_pct']}% of bus time "
                            f"({pfm['unanswered']} polls, highest address polled {max(mm.values(), default=0)}). "
                            "PFM rate is set by each master's Npoll (not Max_Master); look for a master with a "
                            "very low Npoll, a node that cannot find a successor, or a bus nearly empty of masters."))
    max_active_mac = max(s["masters"], default=0)
    est_mm = max(pfm["max_master_estimate"].values(), default=0)
    if pfm["unanswered"] >= 20 and (est_mm - max_active_mac) >= 30:
        rec_mm = min(127, max_active_mac + 2)
        out.append(_finding(
            "info",
            "max-master-waste",
            f"Max_Master appears set near {est_mm} while highest active master MAC is {max_active_mac} "
            f"({pfm['unanswered']} unanswered PFM polls). Consider tightening Max_Master to {rec_mm} on all masters.",
        ))

    for mac, d in r["devices"].items():
        if d["conflicting_instances"]:
            out.append(_finding("critical", "address-collision",
                                f"MAC {mac} announced device instances {d['conflicting_instances']}: two "
                                "devices share an MS/TP address (or one is being re-addressed).", [mac]))

    if s["utilization_pct"] >= cfg.utilization_warn_pct:
        out.append(_finding("warn", "high-utilization", f"Bus utilization {s['utilization_pct']}% at "
                            f"{cfg.baud} baud."))
    who_is = r["traffic"]["broadcast_services"].get("Who-Is", 0)
    if who_is / max(s["duration_s"], 1e-9) > 5:
        out.append(_finding("warn", "who-is-storm", f"{who_is} Who-Is broadcasts "
                            f"({who_is / s['duration_s']:.1f}/s)."))
    if r["gaps"]["timestamp_overlaps"] > 0.01 * s["frames"]:
        out.append(_finding("info", "timestamp-jitter",
                            f"{r['gaps']['timestamp_overlaps']} frames overlap in time at {cfg.baud} baud: "
                            "wrong --baud, wrong --ts-ref, or adapter/OS buffering. Timing metrics are unreliable."))
    order = {"critical": 0, "warn": 1, "info": 2}
    out.sort(key=lambda x: order[x["severity"]])
    return out
