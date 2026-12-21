"""Live capture from an RS-485 serial adapter to a Wireshark-readable pcap (I/O adapter).

Requires `pyserial` (pip install pyserial). The adapter must be a *listen-only*
connection to the trunk (A/B/ground), 8N1 at the trunk's baud rate. Framing is done
by the pure StreamFramer; this module only moves bytes and timestamps.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..pcapio import encode_pcap
from .framer import StreamFramer
from .serial_io import open_serial_port


def capture_serial(port: str, baud: int, out_path: str | Path, duration_s: float | None = None,
                   progress=None) -> dict:
    framer = StreamFramer()
    frames = []
    start = time.monotonic()
    # Anchor monotonic timestamps to wall clock once so the pcap carries real time.
    epoch_offset_ns = time.time_ns() - time.monotonic_ns()
    with open_serial_port(port, baud, timeout=0.005) as ser:
        try:
            while duration_s is None or time.monotonic() - start < duration_s:
                waiting = getattr(ser, "in_waiting", 0) or 1
                chunk = ser.read(waiting)
                now = time.monotonic_ns()
                if chunk:
                    frames += framer.feed(now + epoch_offset_ns, chunk)
                else:
                    frames += framer.flush(now + epoch_offset_ns)
                if progress and len(frames) % 500 == 0 and frames:
                    progress(len(frames))
        except KeyboardInterrupt:
            pass
    Path(out_path).write_bytes(encode_pcap(frames))
    s = framer.stats
    return {
        "frames": len(frames),
        "header_crc_errors": s.header_crc_errors,
        "data_crc_errors": s.data_crc_errors,
        "noise_bytes": s.noise_bytes,
        "aborted_frames": s.aborted_frames,
        "path": str(out_path),
    }
