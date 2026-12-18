"""Rolling live-traffic model: decoded frame log, per-node table, counters (pure, deterministic).

All time comes from frame timestamps, never a clock, so replaying the same frames
always yields the same snapshot. Thread-safety is the adapter's job (see live.py).
"""

from __future__ import annotations

from collections import Counter, deque

from .. import bacnet
from ..decode import decode
from .frames import DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY, POLL_FOR_MASTER, TOKEN, MstpFrame

QUIET_TYPES = frozenset({TOKEN, POLL_FOR_MASTER})  # housekeeping frames most views hide by default
UTIL_WINDOW_NS = 10_000_000_000


class TrafficLog:
    def __init__(self, baud: int = 38400, capacity: int = 20_000, vendor_names: dict[int, str] | None = None):
        self.baud = baud
        self.vendor_names = dict(vendor_names or {})
        self._entries: deque[dict] = deque(maxlen=capacity)
        self._window: deque[tuple[int, int]] = deque()  # (ts_ns, wire_bytes) within UTIL_WINDOW_NS
        self._window_bytes = 0
        self._seq = 0
        self._first_ts: int | None = None
        self._last_ts: int | None = None
        self.nodes: dict[int, dict] = {}
        self.type_counts: Counter[str] = Counter()
        self.service_counts: Counter[str] = Counter()
        self.crc_errors = 0
        self.total_wire_bytes = 0

    @property
    def last_seq(self) -> int:
        return self._seq

    def add(self, frame: MstpFrame) -> dict:
        """Decode and store one frame; returns the stored entry (with its `seq` and relative `t`)."""
        e = decode(frame, self.vendor_names)
        self._seq += 1
        if self._first_ts is None:
            self._first_ts = frame.ts_ns
        self._last_ts = frame.ts_ns
        e["seq"] = self._seq
        e["t"] = round((frame.ts_ns - self._first_ts) / 1e9, 6)
        self._entries.append(e)

        self.type_counts[e["type"]] += 1
        self.total_wire_bytes += e["wire_bytes"]
        if not e["ok"]:
            self.crc_errors += 1
        if e["service"] and frame.frame_type in (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY):
            self.service_counts[e["service"]] += 1
        self._window.append((frame.ts_ns, e["wire_bytes"]))
        self._window_bytes += e["wire_bytes"]
        while self._window and frame.ts_ns - self._window[0][0] > UTIL_WINDOW_NS:
            self._window_bytes -= self._window.popleft()[1]
        if e["header_crc_ok"]:
            self._touch_node(e, frame)
        return e

    def _touch_node(self, e: dict, frame: MstpFrame) -> None:
        n = self.nodes.setdefault(e["src"], {
            "mac": e["src"], "frames": 0, "data_frames": 0, "last_t": 0.0,
            "device_instance": None, "vendor_id": None, "vendor": None,
        })
        n["frames"] += 1
        n["last_t"] = e["t"]
        if frame.frame_type in (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY):
            n["data_frames"] += 1
        if e["device_instance"] is not None:
            n["device_instance"], n["vendor_id"] = e["device_instance"], e["vendor_id"]
            v = e["vendor_id"]
            n["vendor"] = self.vendor_names.get(v) or bacnet.VENDOR_NAMES.get(v)

    def since(self, seq: int, limit: int = 2000) -> tuple[list[dict], int]:
        """Entries with seq > `seq` (oldest first, at most `limit`) and the newest seq returned.

        If the consumer fell behind the ring buffer, the gap is simply skipped; callers
        can detect it because the first returned seq is greater than seq + 1.
        """
        out = [e for e in self._entries if e["seq"] > seq][:limit]
        return out, (out[-1]["seq"] if out else seq)

    def utilization_pct(self) -> float:
        """Bus occupancy over the last 10 s of *capture time* (10 bits per octet on the wire)."""
        if len(self._window) < 2:
            return 0.0
        span_ns = max(self._window[-1][0] - self._window[0][0], 1)
        busy_s = self._window_bytes * 10 / self.baud
        return round(min(100.0, 100.0 * busy_s / (span_ns / 1e9)), 2)

    def rate_fps(self) -> float:
        if len(self._window) < 2:
            return 0.0
        span_ns = max(self._window[-1][0] - self._window[0][0], 1)
        return round(len(self._window) / (span_ns / 1e9), 1)

    def snapshot(self) -> dict:
        return {
            "protocol": "mstp",
            "baud": self.baud,
            "frames": self._seq,
            "last_seq": self._seq,
            "elapsed_s": round(((self._last_ts or 0) - (self._first_ts or 0)) / 1e9, 3),
            "frames_per_s": self.rate_fps(),
            "utilization_pct": self.utilization_pct(),
            "crc_errors": self.crc_errors,
            "types": dict(self.type_counts),
            "services": dict(self.service_counts.most_common(15)),
            "nodes": [self.nodes[k] for k in sorted(self.nodes)],
        }
