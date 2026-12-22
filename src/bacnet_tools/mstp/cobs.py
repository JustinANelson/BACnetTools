"""COBS encoding for MS/TP extended frames (ASHRAE 135 clause 9, RFC 8163 appendices B and C).

Extended frames carry `COBS(data) + COBS(CRC-32K)`, with every octet XORed with 0x55 so
that the preamble octet never appears inside a frame.
"""

from __future__ import annotations

from .crc import crc32k

MASK = 0x55
CRC_FIELD_LEN = 5  # a 4-octet CRC-32K always encodes to 5 octets


def cobs_encode(data: bytes) -> bytes:
    out = bytearray()
    block = bytearray()
    ended_full = False  # a full 254-octet block implies no trailing zero
    for b in data:
        ended_full = False
        if b:
            block.append(b)
            if len(block) < 254:
                continue
            ended_full = True
        out.append(len(block) + 1)
        out += block
        block.clear()
    if not ended_full:
        out.append(len(block) + 1)
        out += block
    return bytes(b ^ MASK for b in out)


def cobs_decode(encoded: bytes) -> bytes | None:
    """Return the original data, or None if the encoding is not valid."""
    raw = bytes(b ^ MASK for b in encoded)
    out = bytearray()
    i = 0
    while i < len(raw):
        code = raw[i]
        if code == 0 or i + code > len(raw):
            return None
        block = raw[i + 1 : i + code]
        if 0 in block:
            return None
        out += block
        i += code
        if code != 255 and i < len(raw):
            out.append(0)
    return bytes(out)


def encode_extended(data: bytes, *, corrupt: bool = False) -> bytes:
    """Return the encoded data and CRC fields for an extended frame."""
    enc = cobs_encode(data)
    crc = crc32k(enc) ^ (0x1234 if corrupt else 0)
    return enc + cobs_encode(crc.to_bytes(4, "little"))


def decode_extended(field: bytes) -> tuple[bytes, bool]:
    """Decode the encoded data and CRC fields -> (data, crc_ok)."""
    enc, enc_crc = field[:-CRC_FIELD_LEN], field[-CRC_FIELD_LEN:]
    crc = cobs_decode(enc_crc)
    if crc is None or len(crc) != 4 or crc32k(enc) != int.from_bytes(crc, "little"):
        return b"", False
    data = cobs_decode(enc)
    return (b"", False) if data is None else (data, True)
