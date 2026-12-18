"""Seeded, deterministic MS/TP bus simulator.

Not a protocol-conformance model: it reproduces the *observable* behaviour that the
analysis cares about (token ring, PFM discovery, request/reply, postponed replies,
dropouts, token loss, CRC damage) so the tools can be tested and demonstrated with
no hardware and no real captures.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .. import bacnet
from .frames import (
    BROADCAST,
    DATA_EXPECTING_REPLY,
    DATA_NOT_EXPECTING_REPLY,
    POLL_FOR_MASTER,
    REPLY_POSTPONED,
    REPLY_TO_POLL_FOR_MASTER,
    TOKEN,
    MstpFrame,
    build_frame,
    decode_frame,
)

T_USAGE_TIMEOUT_NS = 20_000_000
T_REPLY_TIMEOUT_NS = 255_000_000
T_NO_TOKEN_NS = 500_000_000
T_SLOT_NS = 10_000_000


@dataclass
class SimNode:
    mac: int
    vendor_id: int = 7  # Siemens
    instance: int = 0
    master: bool = True
    reply_delay_ms: float = 4.0  # time to answer a request addressed to this node
    postpone_prob: float = 0.0  # masters only: chance of Reply Postponed
    postponed_extra_ms: float = 0.0  # additional internal delay before the real reply
    turnaround_ms: float = 1.5  # token received -> first frame / pass
    extra_hold_ms: float = 0.0  # artificial processing stall while holding the token
    request_prob: float = 0.0  # per token turn, chance of issuing a ReadProperty
    targets: tuple = ()
    max_info_frames: int = 1
    corrupt_prob: float = 0.0  # chance a data frame sent by this node has a bad data CRC
    absent: tuple = ()  # ((t0_s, t1_s), ...) windows when the node is off the bus

    def __post_init__(self) -> None:
        if not self.instance:
            self.instance = 1000 + self.mac


@dataclass
class SimConfig:
    nodes: list = field(default_factory=list)
    duration_s: float = 60.0
    baud: int = 38400
    seed: int = 1
    max_master: int = 127
    npoll: int = 50
    start_ns: int = 1_700_000_000_000_000_000
    token_loss_at_s: tuple = ()
    announce: bool = True  # I-Am from every node on its first token turn


def _wire_ns(nbytes: int, baud: int) -> int:
    return nbytes * 10 * 1_000_000_000 // baud


def simulate(cfg: SimConfig) -> list[MstpFrame]:
    rng = random.Random(cfg.seed)
    nodes = {n.mac: n for n in cfg.nodes}
    masters = sorted(m for m, n in nodes.items() if n.master)
    if len(masters) < 2:
        raise ValueError("need at least two master nodes")
    frames: list[MstpFrame] = []
    t = cfg.start_ns
    end = cfg.start_ns + int(cfg.duration_s * 1e9)

    def rel_s(ts: int) -> float:
        return (ts - cfg.start_ns) / 1e9

    def present(mac: int, ts: int) -> bool:
        return not any(a <= rel_s(ts) < b for a, b in nodes[mac].absent)

    def emit(ts: int, ftype: int, dst: int, src: int, data: bytes = b"", corrupt: bool = False) -> int:
        raw = build_frame(ftype, dst, src, data, corrupt_data=corrupt and bool(data))
        frames.append(decode_frame(raw, ts))
        return ts + _wire_ns(len(raw), cfg.baud)

    def jitter(ms: float) -> int:
        return int(ms * 1e6 * (0.9 + 0.2 * rng.random()))

    ring = [m for m in masters if present(m, t)]
    pending_join = [m for m in masters if m not in ring]
    token_count = {m: 0 for m in masters}
    poll_next = {m: (m + 1) % (cfg.max_master + 1) for m in masters}
    announced: set = set()
    reply_queue: dict[int, list] = {m: [] for m in masters}
    invoke = {m: 0 for m in nodes}
    losses = sorted(cfg.token_loss_at_s)
    holder = ring[0]

    def next_in_ring(mac: int) -> int:
        later = [m for m in ring if m > mac]
        return later[0] if later else ring[0]

    def send_request(ts: int, client: int) -> int:
        c = nodes[client]
        target = nodes[c.targets[rng.randrange(len(c.targets))]]
        invoke[client] = (invoke[client] + 1) % 256
        inv = invoke[client]
        ts = emit(ts, DATA_EXPECTING_REPLY, target.mac, client,
                  bacnet.encode_read_property_request(inv, 0, 1), rng.random() < c.corrupt_prob)
        if not present(target.mac, ts):
            return ts + T_REPLY_TIMEOUT_NS
        ack = bacnet.encode_read_property_ack(inv, 0, 1)
        if target.master and rng.random() < target.postpone_prob:
            ts = emit(ts + jitter(3.0), REPLY_POSTPONED, client, target.mac)
            reply_queue[target.mac].append((client, ack, jitter(target.postponed_extra_ms)))
            return ts
        ts += jitter(target.reply_delay_ms)
        return emit(ts, DATA_NOT_EXPECTING_REPLY, client, target.mac, ack, rng.random() < target.corrupt_prob)

    while t < end:
        if losses and rel_s(t) >= losses[0]:
            losses.pop(0)
            first = min(m for m in ring if present(m, t))
            t += T_NO_TOKEN_NS + T_SLOT_NS * first
            holder = first
            t = emit(t, POLL_FOR_MASTER, (first + 1) % (cfg.max_master + 1), first)
            t += T_USAGE_TIMEOUT_NS
        # --- one token turn for `holder` ---------------------------------
        h = nodes[holder]
        token_count[holder] += 1
        if cfg.announce and holder not in announced:
            announced.add(holder)
            t = emit(t, DATA_NOT_EXPECTING_REPLY, BROADCAST, holder, bacnet.encode_i_am(h.instance, h.vendor_id))
            if holder == masters[0]:
                t = emit(t + jitter(1.0), DATA_NOT_EXPECTING_REPLY, BROADCAST, holder, bacnet.encode_who_is())
        t += jitter(h.extra_hold_ms) if h.extra_hold_ms else 0
        for _ in range(h.max_info_frames):
            if reply_queue[holder]:
                client, ack, wait = reply_queue[holder].pop(0)
                t = emit(t + wait, DATA_NOT_EXPECTING_REPLY, client, holder, ack, rng.random() < h.corrupt_prob)
            elif h.targets and rng.random() < h.request_prob:
                t = send_request(t, holder)
        # --- poll for master every npoll turns ---------------------------
        if token_count[holder] % cfg.npoll == 0:
            ns = next_in_ring(holder)
            span = (ns - holder) % (cfg.max_master + 1) or (cfg.max_master + 1)
            if span > 1:
                addr = poll_next[holder]
                if not 0 < (addr - holder) % (cfg.max_master + 1) < span:
                    addr = (holder + 1) % (cfg.max_master + 1)
                poll_next[holder] = (addr + 1) % (cfg.max_master + 1)
                t = emit(t + jitter(1.0), POLL_FOR_MASTER, addr, holder)
                joiner = addr if addr in pending_join and present(addr, t) else None
                if joiner is not None:
                    t = emit(t + jitter(nodes[joiner].turnaround_ms), REPLY_TO_POLL_FOR_MASTER, holder, joiner)
                    pending_join.remove(joiner)
                    ring.append(joiner)
                    ring.sort()
                else:
                    t += T_USAGE_TIMEOUT_NS
        # --- pass the token ----------------------------------------------
        while True:
            ns = next_in_ring(holder)
            t = emit(t + jitter(1.0), TOKEN, ns, holder)
            if present(ns, t):
                break
            t += T_USAGE_TIMEOUT_NS
            t = emit(t, TOKEN, ns, holder)  # one retry, then give up on the node
            t += T_USAGE_TIMEOUT_NS
            ring.remove(ns)
            pending_join.append(ns)
            if len(ring) < 2:
                t = end
                break
        t += jitter(nodes[ns].turnaround_ms)
        holder = ns

    return frames
