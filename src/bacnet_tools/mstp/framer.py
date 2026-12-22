"""Turn a timestamped raw serial byte stream into MS/TP frames (pure, deterministic)."""

from __future__ import annotations

from dataclasses import dataclass

from .crc import header_crc
from .frames import HEADER_WIRE_BYTES, MstpFrame, decode_data_field, is_cobs_type, length_ok

FRAME_ABORT_NS = 100_000_000  # an unfinished frame is abandoned after this much silence (Tframe_abort ~95 ms)


@dataclass
class FramerStats:
    noise_bytes: int = 0
    header_crc_errors: int = 0
    data_crc_errors: int = 0
    aborted_frames: int = 0
    frames: int = 0


class StreamFramer:
    """Feed chunks with `feed(ts_ns, bytes)`; collect MstpFrames from the return value.

    Frames with bad CRCs are *emitted* (flagged) so a capture preserves evidence of
    bus damage. Resynchronisation after a bad header advances one byte at a time.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._ts: list[int] = []
        self.stats = FramerStats()

    def feed(self, ts_ns: int, chunk: bytes) -> list[MstpFrame]:
        self._buf += chunk
        self._ts += [ts_ns] * len(chunk)
        return self._drain()

    def flush(self, now_ns: int) -> list[MstpFrame]:
        """Abandon a stalled partial frame; call periodically while the bus is idle."""
        out: list[MstpFrame] = []
        if self._buf and now_ns - self._ts[-1] > FRAME_ABORT_NS:
            self.stats.aborted_frames += 1
            self._consume(1)  # skip the stale preamble byte and rescan
            out = self._drain()
        return out

    def _consume(self, n: int) -> None:
        del self._buf[:n]
        del self._ts[:n]

    def _drain(self) -> list[MstpFrame]:
        out: list[MstpFrame] = []
        while True:
            idx = self._buf.find(b"\x55\xff")
            if idx < 0:
                # keep a trailing 0x55: it may be the first half of a preamble
                keep = 1 if self._buf.endswith(b"\x55") else 0
                drop = len(self._buf) - keep
                if drop:
                    self.stats.noise_bytes += drop
                    self._consume(drop)
                return out
            if idx:
                self.stats.noise_bytes += idx
                self._consume(idx)
            if len(self._buf) < HEADER_WIRE_BYTES:
                return out
            hdr = bytes(self._buf[2:7])
            ts = self._ts[0]
            length = (hdr[3] << 8) | hdr[4]
            if header_crc(hdr) != self._buf[7] or not length_ok(hdr[0], length):
                self.stats.header_crc_errors += 1
                out.append(self._frame(ts, hdr, bytes(self._buf[:8]), b"", False, False))
                self._consume(1)
                continue
            if length == 0:
                out.append(self._frame(ts, hdr, bytes(self._buf[:8]), b"", True, True))
                self._consume(8)
                continue
            total = HEADER_WIRE_BYTES + length + 2
            if is_cobs_type(hdr[0]):
                # 0x55 cannot occur inside an extended frame, so one means the frame was cut short.
                # Stop there: the next frame probably starts at that octet.
                cut = self._buf.find(b"\x55", HEADER_WIRE_BYTES, total)
                if cut >= 0:
                    self.stats.data_crc_errors += 1
                    out.append(self._frame(ts, hdr, bytes(self._buf[:cut]), b"", True, False))
                    self._consume(cut)
                    continue
            if len(self._buf) < total:
                return out
            payload, ok = decode_data_field(hdr[0], bytes(self._buf[8:total]))
            if not ok:
                self.stats.data_crc_errors += 1
            out.append(self._frame(ts, hdr, bytes(self._buf[:total]), payload, True, ok))
            self._consume(total)

    def _frame(self, ts, hdr, raw, payload, hok, dok) -> MstpFrame:
        self.stats.frames += 1
        return MstpFrame(ts, hdr[0], hdr[1], hdr[2], (hdr[3] << 8) | hdr[4], payload, hok, dok, raw)
