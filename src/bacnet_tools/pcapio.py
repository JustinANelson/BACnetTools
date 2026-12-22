"""pcap / pcapng reading and pcap writing for BACnet MS/TP and BACnet/IP captures (I/O adapter).

Supports:
- LINKTYPE_BACNET_MS_TP (165)
- LINKTYPE_ETHERNET (1, including 802.1Q/QinQ VLAN tags)
- LINKTYPE_RAW (101)
- LINKTYPE_LINUX_SLL (113) and LINKTYPE_LINUX_SLL2 (276), written by `tcpdump -i any`
- LINKTYPE_NULL (0)

Timestamps are kept as integer nanoseconds.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .bip.bvlc import BVLC_TYPE_BIP, BipPacket, decode_bvlc
from .mstp.frames import MstpFrame, decode_frame

LINKTYPE_NULL = 0
LINKTYPE_ETHERNET = 1
LINKTYPE_RAW = 101
LINKTYPE_LINUX_SLL = 113
LINKTYPE_BACNET_MS_TP = 165
LINKTYPE_LINUX_SLL2 = 276

IP_LINKTYPES = frozenset({LINKTYPE_NULL, LINKTYPE_ETHERNET, LINKTYPE_RAW, LINKTYPE_LINUX_SLL, LINKTYPE_LINUX_SLL2})


class CaptureError(ValueError):
    pass


@dataclass
class Capture:
    protocol: str = "mstp"
    frames: list[MstpFrame] = field(default_factory=list)
    packets: list[BipPacket] = field(default_factory=list)
    skipped_records: int = 0
    non_bacnet_packets: int = 0
    path: str = ""


def _iter_pcap(data: bytes):
    magic = data[:4]
    table = {
        b"\xd4\xc3\xb2\xa1": ("<", 1000),
        b"\xa1\xb2\xc3\xd4": (">", 1000),
        b"\x4d\x3c\xb2\xa1": ("<", 1),
        b"\xa1\xb2\x3c\x4d": (">", 1),
    }
    if magic not in table:
        raise CaptureError("not a pcap file")
    endian, ns_per_unit = table[magic]
    if len(data) < 24:
        raise CaptureError("truncated pcap header")
    linktype = struct.unpack_from(endian + "I", data, 20)[0]
    pos = 24
    while pos + 16 <= len(data):
        sec, frac, caplen, _orig = struct.unpack_from(endian + "IIII", data, pos)
        pos += 16
        if pos + caplen > len(data):
            break  # truncated final record
        yield sec * 1_000_000_000 + frac * ns_per_unit, linktype, data[pos : pos + caplen]
        pos += caplen


def _iter_pcapng(data: bytes):
    endian = "<"
    pos = 0
    interfaces: list[tuple[int, int]] = []  # (linktype, ns_per_tick)
    while pos + 12 <= len(data):
        if data[pos : pos + 4] == b"\x0a\x0d\x0d\x0a":  # section header block
            bom = data[pos + 8 : pos + 12]
            if bom == b"\x4d\x3c\x2b\x1a":
                endian = "<"
            elif bom == b"\x1a\x2b\x3c\x4d":
                endian = ">"
            else:
                raise CaptureError("bad pcapng byte-order magic")
            interfaces = []
        btype, blen = struct.unpack_from(endian + "II", data, pos)
        if blen < 12 or pos + blen > len(data):
            break
        body = data[pos + 8 : pos + blen - 4]
        if btype == 1:  # interface description
            linktype = struct.unpack_from(endian + "H", body, 0)[0]
            ns_per_tick = 1000  # default if_tsresol = 6 (microseconds)
            opts = body[8:]
            o = 0
            while o + 4 <= len(opts):
                code, olen = struct.unpack_from(endian + "HH", opts, o)
                if code == 0:
                    break
                if code == 9 and olen >= 1:  # if_tsresol
                    v = opts[o + 4]
                    ns_per_tick = (
                        round(1e9 / 10 ** (v & 0x7F)) if not v & 0x80 else round(1e9 / 2 ** (v & 0x7F))
                    )
                o += 4 + ((olen + 3) & ~3)
            interfaces.append((linktype, max(1, ns_per_tick)))
        elif btype == 6 and interfaces:  # enhanced packet block
            if_id, ts_hi, ts_lo, caplen, _orig = struct.unpack_from(endian + "IIIII", body, 0)
            linktype, ns_per_tick = interfaces[min(if_id, len(interfaces) - 1)]
            ticks = (ts_hi << 32) | ts_lo
            yield ticks * ns_per_tick, linktype, body[20 : 20 + caplen]
        pos += (blen + 3) & ~3 if blen % 4 else blen
    return


def _extract_ipv4(linktype: int, payload: bytes) -> bytes | None:
    if linktype == LINKTYPE_RAW:
        return payload
    if linktype == LINKTYPE_NULL:
        if len(payload) < 4:
            return None
        af_le = struct.unpack_from("<I", payload, 0)[0]
        af_be = struct.unpack_from(">I", payload, 0)[0]
        return payload[4:] if (af_le == 2 or af_be == 2) else None
    if linktype == LINKTYPE_LINUX_SLL:
        if len(payload) < 16:
            return None
        etype = struct.unpack_from(">H", payload, 14)[0]
        return payload[16:] if etype == 0x0800 else None
    if linktype == LINKTYPE_LINUX_SLL2:
        if len(payload) < 20:
            return None
        etype = struct.unpack_from(">H", payload, 0)[0]
        return payload[20:] if etype == 0x0800 else None
    if linktype == LINKTYPE_ETHERNET:
        if len(payload) < 14:
            return None
        etype = struct.unpack_from(">H", payload, 12)[0]
        off = 14
        while etype in (0x8100, 0x88A8) and off + 4 <= len(payload):
            etype = struct.unpack_from(">H", payload, off + 2)[0]
            off += 4
        return payload[off:] if etype == 0x0800 else None
    return None


def _decode_bip_record(ts_ns: int, linktype: int, raw_link: bytes) -> BipPacket | None:
    ip = _extract_ipv4(linktype, raw_link)
    if ip is None or len(ip) < 20 or (ip[0] >> 4) != 4:
        return None
    ihl = (ip[0] & 0x0F) * 4
    if ihl < 20 or len(ip) < ihl + 8 or ip[9] != 17:  # UDP only
        return None
    total_len = min(len(ip), struct.unpack_from(">H", ip, 2)[0])
    if total_len < ihl + 8:
        return None
    src_ip = f"{ip[12]}.{ip[13]}.{ip[14]}.{ip[15]}"
    dst_ip = f"{ip[16]}.{ip[17]}.{ip[18]}.{ip[19]}"
    udp = ip[ihl:total_len]
    src_port, dst_port, udp_len = struct.unpack_from(">HHH", udp, 0)
    bvlc = udp[8 : min(len(udp), udp_len)]
    if len(bvlc) < 4 or bvlc[0] != BVLC_TYPE_BIP:
        return None
    is_bacnet_port = (47808 <= src_port <= 47823) or (47808 <= dst_port <= 47823)
    bvlc_len = (bvlc[2] << 8) | bvlc[3]
    if not is_bacnet_port and bvlc_len != len(bvlc):
        return None
    return decode_bvlc(bvlc, ts_ns=ts_ns, src_ip=src_ip, src_port=src_port, dst_ip=dst_ip, dst_port=dst_port)


def parse_capture_bytes(data: bytes, path: str = "", proto: str = "auto") -> Capture:
    if data[:4] == b"\x0a\x0d\x0d\x0a":
        records = _iter_pcapng(data)
    else:
        records = _iter_pcap(data)

    detected = proto if proto != "auto" else None
    cap = Capture(protocol=(detected or "mstp"), path=path)

    for ts_ns, linktype, payload in records:
        if detected is None:
            if linktype == LINKTYPE_BACNET_MS_TP:
                detected = "mstp"
            elif linktype in IP_LINKTYPES:
                detected = "ip"
            else:
                raise CaptureError(f"unsupported link type {linktype}")
            cap.protocol = "bacnet-ip" if detected == "ip" else "mstp"

        if detected == "mstp":
            if linktype != LINKTYPE_BACNET_MS_TP:
                raise CaptureError(
                    f"unsupported link type {linktype}; expected {LINKTYPE_BACNET_MS_TP} (BACNET_MS_TP)."
                )
            frame = decode_frame(payload, ts_ns)
            if frame is None:
                cap.skipped_records += 1
            else:
                cap.frames.append(frame)
        else:
            if linktype not in IP_LINKTYPES:
                raise CaptureError(f"unsupported link type {linktype} for BACnet/IP capture")
            pkt = _decode_bip_record(ts_ns, linktype, payload)
            if pkt is None:
                cap.non_bacnet_packets += 1
            else:
                cap.packets.append(pkt)
    return cap


def read_capture(path: str | Path, proto: str = "auto") -> Capture:
    p = Path(path)
    return parse_capture_bytes(p.read_bytes(), str(p), proto=proto)


def encode_pcap(frames: list[MstpFrame]) -> bytes:
    out = bytearray(struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, LINKTYPE_BACNET_MS_TP))
    for f in frames:
        sec, nsec = divmod(f.ts_ns, 1_000_000_000)
        out += struct.pack("<IIII", sec, nsec, len(f.raw), len(f.raw)) + f.raw
    return bytes(out)


def write_pcap(path: str | Path, frames: list[MstpFrame]) -> None:
    Path(path).write_bytes(encode_pcap(frames))


def _ip_checksum(hdr: bytes) -> int:
    s = 0
    for i in range(0, len(hdr), 2):
        s += (hdr[i] << 8) | hdr[i + 1]
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def _ip4_bytes(ip: str) -> bytes:
    parts = [int(x) for x in ip.split(".")]
    if len(parts) != 4:
        return b"\x7f\x00\x00\x01"
    return bytes(parts)


def encode_bip_pcap(packets: list[BipPacket]) -> bytes:
    """Encode BACnet/IP packets as Ethernet/IPv4/UDP records (linktype 1) for Wireshark."""
    out = bytearray(struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, LINKTYPE_ETHERNET))
    for p in packets:
        dst_mac = b"\xff\xff\xff\xff\xff\xff" if p.is_broadcast else b"\x02\x00\x00\x00\x00\x01"
        src_mac = b"\x02\x00\x00\x00\x00\x02"
        eth = dst_mac + src_mac + b"\x08\x00"

        udp_len = 8 + len(p.raw)
        ip_len = 20 + udp_len
        ip_hdr = bytearray(struct.pack(
            ">BBHHHBBH4s4s",
            0x45, 0, ip_len, 0, 0, 64, 17, 0,
            _ip4_bytes(p.src_ip), _ip4_bytes(p.dst_ip),
        ))
        csum = _ip_checksum(bytes(ip_hdr))
        struct.pack_into(">H", ip_hdr, 10, csum)
        udp_hdr = struct.pack(">HHHH", p.src_port, p.dst_port, udp_len, 0)
        rec = eth + bytes(ip_hdr) + udp_hdr + p.raw

        sec, nsec = divmod(p.ts_ns, 1_000_000_000)
        out += struct.pack("<IIII", sec, nsec, len(rec), len(rec)) + rec
    return bytes(out)


def write_bip_pcap(path: str | Path, packets: list[BipPacket]) -> None:
    Path(path).write_bytes(encode_bip_pcap(packets))
