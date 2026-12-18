"""Rolling live-traffic model for BACnet/IP: decoded packet log, endpoint table, counters (pure, deterministic)."""

from __future__ import annotations

from collections import Counter, deque

from .. import bacnet
from ..decode import decode_bip
from .bvlc import ORIGINAL_BROADCAST_NPDU, ORIGINAL_UNICAST_NPDU, BipPacket

UTIL_WINDOW_NS = 10_000_000_000


class BipTrafficLog:
    def __init__(self, capacity: int = 20_000, vendor_names: dict[int, str] | None = None):
        self.vendor_names = dict(vendor_names or {})
        self._entries: deque[dict] = deque(maxlen=capacity)
        self._window: deque[tuple[int, int]] = deque()
        self._window_bytes = 0
        self._seq = 0
        self._first_ts: int | None = None
        self._last_ts: int | None = None
        self.nodes: dict[str, dict] = {}
        self.type_counts: Counter[str] = Counter()
        self.service_counts: Counter[str] = Counter()
        self.crc_errors = 0  # malformed BVLC packets (kept compatible with UI counter)
        self.total_wire_bytes = 0

    @property
    def last_seq(self) -> int:
        return self._seq

    def add(self, pkt: BipPacket) -> dict:
        e = decode_bip(pkt, self.vendor_names)
        self._seq += 1
        if self._first_ts is None:
            self._first_ts = pkt.ts_ns
        self._last_ts = pkt.ts_ns
        e["seq"] = self._seq
        e["t"] = round((pkt.ts_ns - self._first_ts) / 1e9, 6)
        self._entries.append(e)

        self.type_counts[e["type"]] += 1
        self.total_wire_bytes += e["wire_bytes"]
        if not e["ok"] or e.get("error_flag"):
            if not e["ok"]:
                self.crc_errors += 1
        if e["service"] and pkt.npdu:
            self.service_counts[e["service"]] += 1

        self._window.append((pkt.ts_ns, e["wire_bytes"]))
        self._window_bytes += e["wire_bytes"]
        while self._window and pkt.ts_ns - self._window[0][0] > UTIL_WINDOW_NS:
            self._window_bytes -= self._window.popleft()[1]

        if e["ok"]:
            self._touch_node(e, pkt)
        return e

    def _touch_node(self, e: dict, pkt: BipPacket) -> None:
        addr = pkt.effective_src
        n = self.nodes.setdefault(addr, {
            "mac": addr, "frames": 0, "data_frames": 0, "last_t": 0.0,
            "device_instance": None, "vendor_id": None, "vendor": None,
        })
        n["frames"] += 1
        n["last_t"] = e["t"]
        if pkt.bvlc_function in (ORIGINAL_UNICAST_NPDU, ORIGINAL_BROADCAST_NPDU) or pkt.npdu:
            n["data_frames"] += 1
        if e["device_instance"] is not None:
            n["device_instance"], n["vendor_id"] = e["device_instance"], e["vendor_id"]
            v = e["vendor_id"]
            n["vendor"] = self.vendor_names.get(v) or bacnet.VENDOR_NAMES.get(v)

    def since(self, seq: int, limit: int = 2000) -> tuple[list[dict], int]:
        out = [e for e in self._entries if e["seq"] > seq][:limit]
        return out, (out[-1]["seq"] if out else seq)

    def kbps(self) -> float:
        if len(self._window) < 2:
            return 0.0
        span_ns = max(self._window[-1][0] - self._window[0][0], 1)
        return round((self._window_bytes * 8 / 1000.0) / (span_ns / 1e9), 2)

    def rate_fps(self) -> float:
        if len(self._window) < 2:
            return 0.0
        span_ns = max(self._window[-1][0] - self._window[0][0], 1)
        return round(len(self._window) / (span_ns / 1e9), 1)

    def snapshot(self) -> dict:
        return {
            "protocol": "bacnet-ip",
            "frames": self._seq,
            "last_seq": self._seq,
            "elapsed_s": round(((self._last_ts or 0) - (self._first_ts or 0)) / 1e9, 3),
            "frames_per_s": self.rate_fps(),
            "kbps": self.kbps(),
            "utilization_pct": 0.0,
            "crc_errors": self.crc_errors,
            "types": dict(self.type_counts),
            "services": dict(self.service_counts.most_common(15)),
            "nodes": [self.nodes[k] for k in sorted(self.nodes)],
        }
