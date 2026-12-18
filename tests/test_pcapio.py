"""I/O layer: pcap and pcapng parsing."""

import struct
import tempfile
import unittest
from pathlib import Path

from bacnet_tools import bacnet
from bacnet_tools.bip.bvlc import encode_broadcast_npdu
from bacnet_tools.bip.scenarios import bip_clean
from bacnet_tools.bip.sim import simulate_bip
from bacnet_tools.mstp.frames import build_frame, decode_frame
from bacnet_tools.pcapio import (
    LINKTYPE_ETHERNET,
    LINKTYPE_LINUX_SLL,
    LINKTYPE_NULL,
    LINKTYPE_RAW,
    CaptureError,
    encode_bip_pcap,
    encode_pcap,
    parse_capture_bytes,
    read_capture,
    write_pcap,
)

T0 = 1_700_000_000_123_456_789


def frames():
    return [
        decode_frame(build_frame(0, 2, 1), T0),
        decode_frame(build_frame(5, 2, 1, b"abc"), T0 + 5_000_000),
        decode_frame(build_frame(6, 1, 2, b"xy", corrupt_data=True), T0 + 9_000_000),
    ]


def pcapng_bytes(linktype=165, tsresol=None, big=False):
    e = ">" if big else "<"

    def block(btype, body):
        body += b"\0" * (-len(body) % 4)
        total = 12 + len(body)
        return struct.pack(e + "II", btype, total) + body + struct.pack(e + "I", total)

    shb = block(0x0A0D0D0A, struct.pack(e + "IHHq", 0x1A2B3C4D, 1, 0, -1))
    opts = b""
    if tsresol is not None:
        opts = struct.pack(e + "HH", 9, 1) + bytes([tsresol]) + b"\0\0\0" + struct.pack(e + "HH", 0, 0)
    idb = block(1, struct.pack(e + "HHI", linktype, 0, 65535) + opts)
    out = shb + idb
    ticks_per_s = 10 ** (tsresol if tsresol is not None else 6)
    for f in frames():
        ticks = f.ts_ns * ticks_per_s // 1_000_000_000
        body = struct.pack(e + "IIIII", 0, ticks >> 32, ticks & 0xFFFFFFFF, len(f.raw), len(f.raw)) + f.raw
        out += block(6, body)
    return out


class PcapTests(unittest.TestCase):
    def test_pcap_roundtrip_preserves_frames_and_ns_timestamps(self):
        cap = parse_capture_bytes(encode_pcap(frames()))
        self.assertEqual(cap.frames, frames())
        self.assertEqual(cap.frames[0].ts_ns, T0)
        self.assertFalse(cap.frames[2].data_crc_ok)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.pcap"
            write_pcap(p, frames())
            self.assertEqual(read_capture(p).frames, frames())

    def test_microsecond_pcap(self):
        hdr = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 165)
        f = decode_frame(build_frame(0, 2, 1))
        rec = struct.pack("<IIII", 10, 250_000, len(f.raw), len(f.raw)) + f.raw
        cap = parse_capture_bytes(hdr + rec)
        self.assertEqual(cap.frames[0].ts_ns, 10_250_000_000)

    def test_big_endian_pcap(self):
        hdr = struct.pack(">IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 165)
        f = decode_frame(build_frame(0, 2, 1))
        rec = struct.pack(">IIII", 3, 5, len(f.raw), len(f.raw)) + f.raw
        self.assertEqual(parse_capture_bytes(hdr + rec).frames[0].ts_ns, 3_000_005_000)

    def test_pcapng_default_microsecond_resolution(self):
        cap = parse_capture_bytes(pcapng_bytes())
        self.assertEqual(len(cap.frames), 3)
        self.assertEqual(cap.frames[1].ts_ns, (T0 + 5_000_000) // 1000 * 1000)
        self.assertEqual(cap.frames[1].data, b"abc")

    def test_pcapng_nanosecond_resolution(self):
        cap = parse_capture_bytes(pcapng_bytes(tsresol=9))
        self.assertEqual([f.ts_ns for f in cap.frames], [f.ts_ns for f in frames()])

    def test_pcapng_big_endian(self):
        self.assertEqual(len(parse_capture_bytes(pcapng_bytes(big=True)).frames), 3)

    def test_wrong_linktype_is_a_clear_error(self):
        with self.assertRaisesRegex(CaptureError, "link type 1"):
            parse_capture_bytes(pcapng_bytes(linktype=1), proto="mstp")
        with self.assertRaisesRegex(CaptureError, "unsupported link type 999"):
            parse_capture_bytes(pcapng_bytes(linktype=999))

    def test_not_a_capture(self):
        with self.assertRaises(CaptureError):
            parse_capture_bytes(b"hello world, definitely not pcap")

    def test_truncated_final_record_ignored(self):
        data = encode_pcap(frames())
        self.assertEqual(len(parse_capture_bytes(data[:-3]).frames), 2)

    def test_undecodable_record_counted(self):
        hdr = struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 165)
        rec = struct.pack("<IIII", 1, 0, 4, 4) + b"\x00\x01\x02\x03"
        cap = parse_capture_bytes(hdr + rec)
        self.assertEqual((len(cap.frames), cap.skipped_records), (0, 1))


def _ipv4_udp_record(src_ip: bytes, dst_ip: bytes, sport: int, dport: int, payload: bytes) -> bytes:
    udp = struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, src_ip, dst_ip)
    return ip + udp


class BipPcapTests(unittest.TestCase):
    def test_encode_bip_pcap_roundtrip_and_autodetect(self):
        pkts = simulate_bip(bip_clean(duration_s=5.0))
        raw = encode_bip_pcap(pkts)
        cap = parse_capture_bytes(raw)
        self.assertEqual(cap.protocol, "bacnet-ip")
        self.assertEqual(len(cap.packets), len(pkts))
        self.assertEqual([p.raw for p in cap.packets], [p.raw for p in pkts])

    def test_linktypes_vlan_raw_sll_null_and_non_bacnet(self):
        bvlc = encode_broadcast_npdu(bacnet.encode_who_is())
        ip_udp = _ipv4_udp_record(b"\x0a\x00\x00\x01", b"\x0a\x00\x00\xff", 47808, 47808, bvlc)
        non_bacnet = _ipv4_udp_record(b"\x0a\x00\x00\x01", b"\x0a\x00\x00\x02", 5353, 5353, b"mdns")

        # Ethernet + 802.1Q VLAN tag (0x8100) + non-BACnet UDP packet
        vlan_rec = b"\xff" * 6 + b"\x02\x00\x00\x00\x00\x02" + b"\x81\x00\x00\x0a\x08\x00" + ip_udp
        eth_non = b"\xff" * 6 + b"\x02\x00\x00\x00\x00\x02" + b"\x08\x00" + non_bacnet
        hdr_eth = struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, LINKTYPE_ETHERNET)
        recs = (
            struct.pack("<IIII", 1, 0, len(vlan_rec), len(vlan_rec)) + vlan_rec
            + struct.pack("<IIII", 2, 0, len(eth_non), len(eth_non)) + eth_non
        )
        cap = parse_capture_bytes(hdr_eth + recs)
        self.assertEqual(cap.protocol, "bacnet-ip")
        self.assertEqual(len(cap.packets), 1)
        self.assertEqual(cap.non_bacnet_packets, 1)

        # Raw IP (101), Linux SLL (113), BSD Null (0)
        for lt, prefix in (
            (LINKTYPE_RAW, b""),
            (LINKTYPE_LINUX_SLL, b"\x00" * 14 + b"\x08\x00"),
            (LINKTYPE_NULL, struct.pack("<I", 2)),
        ):
            rec = prefix + ip_udp
            hdr = struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, lt)
            pkt_hdr = struct.pack("<IIII", 1, 0, len(rec), len(rec))
            c = parse_capture_bytes(hdr + pkt_hdr + rec)
            self.assertEqual(len(c.packets), 1, f"linktype={lt}")
            self.assertEqual(c.packets[0].src_ip, "10.0.0.1")


if __name__ == "__main__":
    unittest.main()
