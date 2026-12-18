"""Seeded, deterministic BACnet/IP traffic simulator.

Domain module: no I/O, no clocks; only `random.Random(cfg.seed)` is used.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .. import bacnet
from ..device import OBJ_ANALOG_INPUT, _encode_error, build_read_property, build_who_is
from .bvlc import (
    BVLC_RESULT,
    FORWARDED_NPDU,
    ORIGINAL_BROADCAST_NPDU,
    ORIGINAL_UNICAST_NPDU,
    REGISTER_FOREIGN_DEVICE,
    BipPacket,
    decode_bvlc,
    encode_broadcast_npdu,
    encode_bvlc_result,
    encode_forwarded_npdu,
    encode_register_foreign_device,
    encode_unicast_npdu,
)


@dataclass
class BipSimNode:
    ip: str
    instance: int
    vendor_id: int = 7
    port: int = 47808
    reply_ms: float = 8.0
    error_rate: float = 0.0
    drop_rate: float = 0.0


@dataclass
class BipSimConfig:
    nodes: list[BipSimNode] = field(default_factory=list)
    client_ip: str = "192.168.10.10"
    broadcast_ip: str = "192.168.10.255"
    bbmd_ip: str | None = None
    duration_s: float = 60.0
    poll_interval_s: float = 1.0
    whois_burst_pps: float = 0.0
    fdr_nak_count: int = 0
    duplicate_instance_ip: str | None = None
    seed: int = 1


def _pkt(ts_ns: int, src_ip: str, dst_ip: str, raw: bytes, src_port: int = 47808, dst_port: int = 47808) -> BipPacket:
    p = decode_bvlc(raw, ts_ns=ts_ns, src_ip=src_ip, src_port=src_port, dst_ip=dst_ip, dst_port=dst_port)
    assert p is not None
    return p


def simulate_bip(cfg: BipSimConfig) -> list[BipPacket]:
    if not cfg.nodes:
        raise ValueError("BipSimConfig requires at least one node")
    rng = random.Random(cfg.seed)
    pkts: list[BipPacket] = []
    t_ns = 1_000_000_000
    end_ns = t_ns + int(cfg.duration_s * 1e9)
    invoke_id = 1

    # Initial discovery Who-Is & I-Am responses
    pkts.append(_pkt(t_ns, cfg.client_ip, cfg.broadcast_ip, encode_broadcast_npdu(build_who_is())))
    for idx, n in enumerate(cfg.nodes):
        iam_npdu = bacnet.encode_i_am(n.instance, n.vendor_id)
        ts = t_ns + (idx + 1) * 5_000_000
        pkts.append(_pkt(ts, n.ip, cfg.broadcast_ip, encode_broadcast_npdu(iam_npdu), n.port, 47808))

    if cfg.duplicate_instance_ip:
        dup = cfg.nodes[0]
        pkts.append(_pkt(
            t_ns + 20_000_000,
            cfg.duplicate_instance_ip,
            cfg.broadcast_ip,
            encode_broadcast_npdu(bacnet.encode_i_am(dup.instance, dup.vendor_id)),
        ))

    if cfg.bbmd_ip:
        fd_ip = "192.168.99.50"
        for k in range(cfg.fdr_nak_count):
            ts = t_ns + 100_000_000 + k * 2_000_000_000
            pkts.append(_pkt(ts, fd_ip, cfg.bbmd_ip, encode_register_foreign_device(60)))
            pkts.append(_pkt(ts + 4_000_000, cfg.bbmd_ip, fd_ip, encode_bvlc_result(0x0030)))
        # Forwarded-NPDU traffic from BBMD
        pkts.append(_pkt(
            t_ns + 250_000_000,
            cfg.bbmd_ip,
            cfg.broadcast_ip,
            encode_forwarded_npdu(cfg.client_ip, 47808, build_who_is()),
        ))

    # Optional broadcast storm
    if cfg.whois_burst_pps > 0:
        step_ns = max(1_000_000, int(1e9 / cfg.whois_burst_pps))
        bt = t_ns + 500_000_000
        while bt < end_ns:
            pkts.append(_pkt(bt, cfg.client_ip, cfg.broadcast_ip, encode_broadcast_npdu(build_who_is())))
            bt += step_ns

    # Periodic polling loop
    cur_ns = t_ns + 1_000_000_000
    step_ns = max(50_000_000, int(cfg.poll_interval_s * 1e9))
    while cur_ns < end_ns:
        for idx, n in enumerate(cfg.nodes):
            req_ts = cur_ns + idx * 10_000_000
            if req_ts >= end_ns:
                break
            iid = invoke_id
            invoke_id = (invoke_id % 255) + 1
            req_npdu = build_read_property(iid, OBJ_ANALOG_INPUT, 1, 85)
            pkts.append(_pkt(req_ts, cfg.client_ip, n.ip, encode_unicast_npdu(req_npdu), 47808, n.port))

            if rng.random() < n.drop_rate:
                continue
            lat_ns = int(max(1.0, n.reply_ms * (0.8 + 0.4 * rng.random())) * 1_000_000)
            if rng.random() < n.error_rate:
                resp_npdu = _encode_error(iid, 12, 1, 31)
            else:
                resp_npdu = bacnet.encode_read_property_ack(iid, OBJ_ANALOG_INPUT, 1, 85)
            pkts.append(_pkt(req_ts + lat_ns, n.ip, cfg.client_ip, encode_unicast_npdu(resp_npdu), n.port, 47808))
        cur_ns += step_ns

    pkts.sort(key=lambda p: p.ts_ns)
    return pkts
