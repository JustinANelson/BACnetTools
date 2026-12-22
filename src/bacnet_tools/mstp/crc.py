"""MS/TP CRCs, per ANSI/ASHRAE 135 Annex G."""

from __future__ import annotations


def _header_step(data: int, crc: int) -> int:
    crc ^= data
    crc = (
        crc
        ^ (crc << 1)
        ^ (crc << 2)
        ^ (crc << 3)
        ^ (crc << 4)
        ^ (crc << 5)
        ^ (crc << 6)
        ^ (crc << 7)
    )
    return (crc & 0xFE) ^ ((crc >> 8) & 1)


def header_crc(header: bytes) -> int:
    """CRC-8 over FrameType..Length (5 bytes), complemented as transmitted."""
    crc = 0xFF
    for b in header:
        crc = _header_step(b, crc)
    return (~crc) & 0xFF


def _data_step(data: int, crc: int) -> int:
    low = (crc & 0xFF) ^ data
    return (
        (crc >> 8)
        ^ (low << 8)
        ^ (low << 3)
        ^ (low << 12)
        ^ (low >> 4)
        ^ (low & 0x0F)
        ^ ((low & 0x0F) << 7)
    ) & 0xFFFF


def data_crc(data: bytes) -> int:
    """CRC-16 over the data field, complemented; sent least-significant byte first."""
    crc = 0xFFFF
    for b in data:
        crc = _data_step(b, crc)
    return (~crc) & 0xFFFF


def _crc32k_table() -> tuple[int, ...]:
    table = []
    for n in range(256):
        for _ in range(8):
            n = (n >> 1) ^ (0xEB31D82E if n & 1 else 0)
        table.append(n)
    return tuple(table)


_CRC32K = _crc32k_table()


def crc32k(data: bytes) -> int:
    """CRC-32K (Koopman) over an extended frame's encoded data, complemented; sent least-significant byte first."""
    crc = 0xFFFFFFFF
    for b in data:
        crc = (crc >> 8) ^ _CRC32K[(crc ^ b) & 0xFF]
    return crc ^ 0xFFFFFFFF
