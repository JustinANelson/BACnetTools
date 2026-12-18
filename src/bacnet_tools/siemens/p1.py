"""Siemens APOGEE P1 (FLN RS-485) gap-based burst framing and analysis (pure domain module).

P1 is a proprietary Siemens RS-485 half-duplex master/subordinate protocol (default 4800 baud,
8N1, addresses 1-98). Because the internal command dictionary is proprietary/NDA-restricted,
this module provides honest physical/timing/burst-level diagnostics without guessing bitfields.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

DEFAULT_P1_BAUD = 4800
NS_MS = 1_000_000


@dataclass(frozen=True)
class P1Burst:
    ts_ns: int
    raw: bytes
    gap_before_ms: float = 0.0


def _summarize(values: Sequence[float]) -> dict:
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


def extract_ascii_hints(data: bytes, min_len: int = 4) -> list[str]:
    """Extract printable ASCII runs from raw binary payloads."""
    out: list[str] = []
    cur: list[int] = []
    for b in data:
        if 32 <= b <= 126:
            cur.append(b)
        else:
            if len(cur) >= min_len:
                out.append(bytes(cur).decode("ascii"))
            cur.clear()
    if len(cur) >= min_len:
        out.append(bytes(cur).decode("ascii"))
    return out


class P1GapFramer:
    """Deterministic RS-485 burst framer using inter-character silence gaps."""

    def __init__(self, gap_ms: float = 12.0):
        self.gap_ns = int(gap_ms * NS_MS)
        self._buf = bytearray()
        self._burst_start_ns = 0
        self._last_rx_ns = 0
        self._last_gap_ms = 0.0

    def feed(self, ts_ns: int, chunk: bytes) -> list[P1Burst]:
        out: list[P1Burst] = []
        if not chunk:
            return out
        if self._buf and (ts_ns - self._last_rx_ns) >= self.gap_ns:
            out.append(P1Burst(self._burst_start_ns, bytes(self._buf), round(self._last_gap_ms, 3)))
            self._last_gap_ms = (ts_ns - self._last_rx_ns) / NS_MS
            self._buf.clear()
            self._burst_start_ns = ts_ns
        elif not self._buf:
            if self._last_rx_ns:
                self._last_gap_ms = max(0.0, (ts_ns - self._last_rx_ns) / NS_MS)
            self._burst_start_ns = ts_ns
        self._buf.extend(chunk)
        self._last_rx_ns = ts_ns
        return out

    def flush(self, now_ns: int) -> list[P1Burst]:
        if self._buf and (now_ns - self._last_rx_ns) >= self.gap_ns:
            b = P1Burst(self._burst_start_ns, bytes(self._buf), round(self._last_gap_ms, 3))
            self._buf.clear()
            return [b]
        return []

    def drain(self) -> list[P1Burst]:
        if not self._buf:
            return []
        b = P1Burst(self._burst_start_ns, bytes(self._buf), round(self._last_gap_ms, 3))
        self._buf.clear()
        return [b]


def analyze_p1_bursts(
    bursts: Sequence[P1Burst],
    baud: int = DEFAULT_P1_BAUD,
    label: str = "",
) -> dict:
    if not bursts:
        return {
            "protocol": "siemens-p1",
            "label": label,
            "baud": baud,
            "summary": {
                "bursts": 0, "total_bytes": 0, "duration_s": 0.0,
                "bursts_per_s": 0.0, "utilization_pct": 0.0,
                "min_len": 0, "max_len": 0, "mean_len": 0.0,
            },
            "gaps_ms": _summarize([]),
            "long_silences": [],
            "length_histogram": {},
            "sample_hex": [],
            "ascii_hints": [],
            "findings": [{
                "severity": "warn",
                "code": "bus-idle",
                "message": "No P1 RS-485 bursts observed. Check polarity (A/B), baud (4800/9600), and COM port.",
                "nodes": [],
            }],
        }

    ordered = sorted(bursts, key=lambda b: b.ts_ns)
    t0 = ordered[0].ts_ns
    t_end = ordered[-1].ts_ns
    dur_s = max((t_end - t0) / 1e9, 0.0)
    lens = [len(b.raw) for b in ordered]
    total_bytes = sum(lens)
    util_pct = round(min(100.0, 100.0 * (total_bytes * 10 / baud) / dur_s), 2) if dur_s > 0 else 0.0
    bps = round(len(ordered) / dur_s, 2) if dur_s > 0 else 0.0

    gaps = [b.gap_before_ms for b in ordered[1:] if b.gap_before_ms > 0]
    long_silences = [
        {"t_s": round((b.ts_ns - t0) / 1e9, 3), "silence_ms": round(b.gap_before_ms, 1)}
        for b in ordered[1:]
        if b.gap_before_ms >= 2000.0
    ]
    long_silences.sort(key=lambda x: -x["silence_ms"])

    hist: Counter[int] = Counter(lens)
    mstp_preambles = sum(1 for b in ordered if b.raw.startswith(b"\x55\xff"))

    ascii_seen: list[str] = []
    seen_set: set[str] = set()
    for b in ordered:
        for h in extract_ascii_hints(b.raw):
            if h not in seen_set and len(ascii_seen) < 25:
                seen_set.add(h)
                ascii_seen.append(h)

    findings: list[dict] = []
    if len(ordered) >= 5 and mstp_preambles / len(ordered) > 0.2:
        findings.append({
            "severity": "warn",
            "code": "possible-mstp-trunk",
            "message": (
                f"{mstp_preambles}/{len(ordered)} bursts start with 0x55 0xFF (BACnet MS/TP preamble). "
                "This trunk may be BACnet MS/TP rather than Siemens P1."
            ),
            "nodes": [],
        })
    if long_silences:
        findings.append({
            "severity": "warn",
            "code": "long-silence",
            "message": f"{len(long_silences)} bus silences >= 2000 ms (longest {long_silences[0]['silence_ms']} ms).",
            "nodes": [],
        })
    if util_pct >= 70.0:
        findings.append({
            "severity": "warn",
            "code": "high-utilization",
            "message": f"P1 trunk utilization is {util_pct}% at {baud} baud.",
            "nodes": [],
        })

    return {
        "protocol": "siemens-p1",
        "label": label,
        "baud": baud,
        "summary": {
            "bursts": len(ordered),
            "total_bytes": total_bytes,
            "duration_s": round(dur_s, 3),
            "bursts_per_s": bps,
            "utilization_pct": util_pct,
            "min_len": min(lens),
            "max_len": max(lens),
            "mean_len": round(total_bytes / len(ordered), 2),
        },
        "gaps_ms": _summarize(gaps),
        "long_silences": long_silences[:10],
        "length_histogram": {str(k): v for k, v in hist.most_common(12)},
        "sample_hex": [
            {"t_s": round((b.ts_ns - t0) / 1e9, 4), "len": len(b.raw), "hex": b.raw[:48].hex()}
            for b in ordered[:10]
        ],
        "ascii_hints": ascii_seen,
        "findings": findings,
    }


def render_p1_text(r: dict) -> str:
    s = r["summary"]
    g = r["gaps_ms"]
    lines = [
        f"=== Siemens P1 (FLN) Analysis: {r.get('label') or 'capture'} ===",
        f"Baud: {r['baud']}  Bursts: {s['bursts']}  Bytes: {s['total_bytes']}  Duration: {s['duration_s']}s  Util: {s['utilization_pct']}%",
        f"Burst len (bytes): min={s['min_len']} mean={s['mean_len']} max={s['max_len']}  Rate: {s['bursts_per_s']} bursts/s",
        f"Inter-burst gap (ms): p50={g['p50']} p95={g['p95']} max={g['max']}",
    ]
    if r["length_histogram"]:
        top = ", ".join(f"{k}B:{v}" for k, v in list(r["length_histogram"].items())[:8])
        lines.append(f"Top burst lengths: {top}")
    if r["ascii_hints"]:
        lines.append(f"ASCII hints: {', '.join(r['ascii_hints'][:10])}")
    lines.append("\n--- findings ---")
    if not r["findings"]:
        lines.append("  (none)")
    else:
        for f in r["findings"]:
            lines.append(f"  [{f['severity'].upper()}] {f['code']}: {f['message']}")
    return "\n".join(lines) + "\n"
