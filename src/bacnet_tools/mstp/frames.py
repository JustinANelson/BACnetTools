"""MS/TP frame model, encoder and decoder."""

from __future__ import annotations

from dataclasses import dataclass, field

from .crc import data_crc, header_crc

PREAMBLE = b"\x55\xff"
BROADCAST = 255
MAX_DATA_LEN = 501
HEADER_WIRE_BYTES = 8  # preamble(2) + type + dst + src + len(2) + header CRC

TOKEN = 0
POLL_FOR_MASTER = 1
REPLY_TO_POLL_FOR_MASTER = 2
TEST_REQUEST = 3
TEST_RESPONSE = 4
DATA_EXPECTING_REPLY = 5
DATA_NOT_EXPECTING_REPLY = 6
REPLY_POSTPONED = 7

FRAME_TYPE_NAMES = {
    TOKEN: "Token",
    POLL_FOR_MASTER: "PollForMaster",
    REPLY_TO_POLL_FOR_MASTER: "ReplyToPollForMaster",
    TEST_REQUEST: "TestRequest",
    TEST_RESPONSE: "TestResponse",
    DATA_EXPECTING_REPLY: "DataExpectingReply",
    DATA_NOT_EXPECTING_REPLY: "DataNotExpectingReply",
    REPLY_POSTPONED: "ReplyPostponed",
}


def frame_type_name(frame_type: int) -> str:
    if frame_type in FRAME_TYPE_NAMES:
        return FRAME_TYPE_NAMES[frame_type]
    return "Proprietary" if frame_type >= 128 else "Reserved"


def wire_bytes_for(length: int) -> int:
    """Bytes on the wire for a well-formed frame with `length` data octets."""
    return HEADER_WIRE_BYTES + (length + 2 if length else 0)


@dataclass(frozen=True)
class MstpFrame:
    ts_ns: int
    frame_type: int
    dst: int
    src: int
    length: int
    data: bytes = b""
    header_crc_ok: bool = True
    data_crc_ok: bool = True
    raw: bytes = field(default=b"", compare=False, repr=False)

    @property
    def ok(self) -> bool:
        return self.header_crc_ok and self.data_crc_ok

    @property
    def type_name(self) -> str:
        return frame_type_name(self.frame_type)

    @property
    def wire_bytes(self) -> int:
        if not self.header_crc_ok and self.raw:
            return len(self.raw)  # length field is untrusted
        return wire_bytes_for(self.length)


def build_frame(
    frame_type: int,
    dst: int,
    src: int,
    data: bytes = b"",
    *,
    corrupt_header: bool = False,
    corrupt_data: bool = False,
) -> bytes:
    if len(data) > MAX_DATA_LEN:
        raise ValueError(f"MS/TP data field limited to {MAX_DATA_LEN} octets")
    hdr = bytes([frame_type, dst, src, len(data) >> 8, len(data) & 0xFF])
    hcrc = header_crc(hdr)
    if corrupt_header:
        hcrc ^= 0x5A
    out = PREAMBLE + hdr + bytes([hcrc])
    if data:
        dcrc = data_crc(data)
        if corrupt_data:
            dcrc ^= 0x1234
        out += data + bytes([dcrc & 0xFF, dcrc >> 8])
    return out


def decode_frame(buf: bytes, ts_ns: int = 0) -> MstpFrame | None:
    """Decode one frame starting at buf[0] (which must be the preamble).

    Returns None if the buffer is not recognisable as a frame header. CRC failures
    and truncation are reported via flags, not exceptions, because damaged frames
    are exactly what the analysis wants to count.
    """
    if len(buf) < HEADER_WIRE_BYTES or buf[:2] != PREAMBLE:
        return None
    hdr = bytes(buf[2:7])
    hcrc_ok = header_crc(hdr) == buf[7]
    ftype, dst, src = hdr[0], hdr[1], hdr[2]
    length = (hdr[3] << 8) | hdr[4]
    if not hcrc_ok:
        return MstpFrame(ts_ns, ftype, dst, src, length, b"", False, length == 0, bytes(buf))
    if length == 0:
        return MstpFrame(ts_ns, ftype, dst, src, 0, b"", True, True, bytes(buf[:8]))
    need = HEADER_WIRE_BYTES + length + 2
    payload = bytes(buf[8 : 8 + length])
    if len(buf) < need or length > MAX_DATA_LEN:
        return MstpFrame(ts_ns, ftype, dst, src, length, payload, True, False, bytes(buf))
    got = buf[8 + length] | (buf[9 + length] << 8)
    return MstpFrame(
        ts_ns, ftype, dst, src, length, payload, True, data_crc(payload) == got, bytes(buf[:need])
    )
