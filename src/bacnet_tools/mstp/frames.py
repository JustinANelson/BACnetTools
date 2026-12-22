"""MS/TP frame model, encoder and decoder."""

from __future__ import annotations

from dataclasses import dataclass, field

from .cobs import decode_extended, encode_extended
from .crc import data_crc, header_crc

PREAMBLE = b"\x55\xff"
BROADCAST = 255
MAX_DATA_LEN = 501
MAX_EXTENDED_DATA_LEN = 1500
MIN_COBS_LENGTH, MAX_COBS_LENGTH = 5, 2043  # Length field limits for COBS-encoded frames
HEADER_WIRE_BYTES = 8  # preamble(2) + type + dst + src + len(2) + header CRC

TOKEN = 0
POLL_FOR_MASTER = 1
REPLY_TO_POLL_FOR_MASTER = 2
TEST_REQUEST = 3
TEST_RESPONSE = 4
DATA_EXPECTING_REPLY = 5
DATA_NOT_EXPECTING_REPLY = 6
REPLY_POSTPONED = 7
EXTENDED_DATA_EXPECTING_REPLY = 32
EXTENDED_DATA_NOT_EXPECTING_REPLY = 33
IPV6_ENCAPSULATION = 34

EXPECTING_REPLY = frozenset({DATA_EXPECTING_REPLY, EXTENDED_DATA_EXPECTING_REPLY})
NOT_EXPECTING_REPLY = frozenset({DATA_NOT_EXPECTING_REPLY, EXTENDED_DATA_NOT_EXPECTING_REPLY})
BACNET_DATA_TYPES = EXPECTING_REPLY | NOT_EXPECTING_REPLY  # frames that carry an NPDU

FRAME_TYPE_NAMES = {
    TOKEN: "Token",
    POLL_FOR_MASTER: "PollForMaster",
    REPLY_TO_POLL_FOR_MASTER: "ReplyToPollForMaster",
    TEST_REQUEST: "TestRequest",
    TEST_RESPONSE: "TestResponse",
    DATA_EXPECTING_REPLY: "DataExpectingReply",
    DATA_NOT_EXPECTING_REPLY: "DataNotExpectingReply",
    REPLY_POSTPONED: "ReplyPostponed",
    EXTENDED_DATA_EXPECTING_REPLY: "ExtendedDataExpectingReply",
    EXTENDED_DATA_NOT_EXPECTING_REPLY: "ExtendedDataNotExpectingReply",
    IPV6_ENCAPSULATION: "IPv6Encapsulation",
}


def frame_type_name(frame_type: int) -> str:
    if frame_type in FRAME_TYPE_NAMES:
        return FRAME_TYPE_NAMES[frame_type]
    return "Proprietary" if frame_type >= 128 else "Reserved"


def is_cobs_type(frame_type: int) -> bool:
    """True for extended frame types, whose data and CRC are COBS-encoded."""
    return 32 <= frame_type <= 127


def length_ok(frame_type: int, length: int) -> bool:
    """True if the header Length field is legal for this frame type."""
    if is_cobs_type(frame_type):
        return length == 0 or MIN_COBS_LENGTH <= length <= MAX_COBS_LENGTH
    return length <= MAX_DATA_LEN


def decode_data_field(frame_type: int, field: bytes) -> tuple[bytes, bool]:
    """Decode everything after the header -> (data, crc_ok)."""
    if is_cobs_type(frame_type):
        return decode_extended(field)
    data = field[:-2]
    return data, data_crc(data) == field[-2] | (field[-1] << 8)


def wire_bytes_for(length: int) -> int:
    """Bytes on the wire for a well-formed frame whose header Length field is `length`.

    This holds for extended frames too: their Length counts the encoded data and CRC, less two.
    """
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
        if self.raw and (not self.header_crc_ok or (is_cobs_type(self.frame_type) and not self.data_crc_ok)):
            return len(self.raw)  # length field is untrusted, or the frame was cut short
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
    extended = is_cobs_type(frame_type) and bool(data)
    limit = MAX_EXTENDED_DATA_LEN if extended else MAX_DATA_LEN
    if len(data) > limit:
        raise ValueError(f"MS/TP data field limited to {limit} octets")
    field_bytes = encode_extended(data, corrupt=corrupt_data) if extended else b""
    length = len(field_bytes) - 2 if extended else len(data)
    hdr = bytes([frame_type, dst, src, length >> 8, length & 0xFF])
    hcrc = header_crc(hdr)
    if corrupt_header:
        hcrc ^= 0x5A
    out = PREAMBLE + hdr + bytes([hcrc])
    if extended:
        out += field_bytes
    elif data:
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
    if len(buf) < need or not length_ok(ftype, length):
        payload = b"" if is_cobs_type(ftype) else bytes(buf[8 : 8 + length])
        return MstpFrame(ts_ns, ftype, dst, src, length, payload, True, False, bytes(buf))
    payload, crc_ok = decode_data_field(ftype, bytes(buf[8:need]))
    return MstpFrame(ts_ns, ftype, dst, src, length, payload, True, crc_ok, bytes(buf[:need]))
