"""Tests for Siemens APOGEE P1 (FLN RS-485) and P2 (BLN/ALN Ethernet) tooling."""

import contextlib
import io
import json
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from bacnet_tools import cli
from bacnet_tools.siemens.adapters import (
    load_p1_jsonl,
    parse_p2_pcap_bytes,
    save_p1_jsonl,
    scan_p2_hosts,
)
from bacnet_tools.siemens.p1 import P1Burst, P1GapFramer, analyze_p1_bursts, render_p1_text
from bacnet_tools.siemens.p2 import analyze_p2_packets, render_p2_text


def _eth_ipv4_tcp(src_ip: bytes, dst_ip: bytes, sport: int, dport: int, flags: int, payload: bytes) -> bytes:
    eth = b"\x02\x00\x00\x00\x00\x01\x02\x00\x00\x00\x00\x02\x08\x00"
    tcp = struct.pack(">HHIIBBHHH", sport, dport, 1, 1, 0x50, flags, 8192, 0, 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0, src_ip, dst_ip)
    return eth + ip + tcp


def _eth_ipv4_udp(src_ip: bytes, dst_ip: bytes, sport: int, dport: int, payload: bytes) -> bytes:
    eth = b"\xff\xff\xff\xff\xff\xff\x02\x00\x00\x00\x00\x02\x08\x00"
    udp = struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, src_ip, dst_ip)
    return eth + ip + udp


class SiemensP1Tests(unittest.TestCase):
    def test_gap_framer_and_analysis(self):
        framer = P1GapFramer(gap_ms=10.0)
        b1 = framer.feed(1_000_000_000, b"\x01\x02\x03")
        self.assertEqual(b1, [])
        b2 = framer.feed(1_020_000_000, b"\x04\x05APOGEE\x06")
        self.assertEqual(len(b2), 1)
        self.assertEqual(b2[0].raw, b"\x01\x02\x03")
        b3 = framer.flush(1_040_000_000)
        self.assertEqual(len(b3), 1)

        bursts = [
            P1Burst(1_000_000_000, b"\x55\xff\x00\x01\x02\x00\x00\xaa", 0.0),
            P1Burst(1_050_000_000, b"\x55\xff\x00\x02\x01\x00\x00\xbb", 50.0),
            P1Burst(3_500_000_000, b"\x01\x02PANEL_01\x03", 2450.0),
            P1Burst(3_550_000_000, b"\x10\x21\x30\x40", 50.0),
            P1Burst(3_600_000_000, b"\x10\x22\x30\x40", 50.0),
        ]
        res = analyze_p1_bursts(bursts, baud=4800, label="fln1")
        self.assertEqual(res["protocol"], "siemens-p1")
        self.assertEqual(res["summary"]["bursts"], 5)
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("possible-mstp-trunk", codes)
        self.assertIn("long-silence", codes)
        self.assertIn("PANEL_01", res["ascii_hints"])
        txt = render_p1_text(res)
        self.assertIn("Siemens P1 (FLN) Analysis", txt)

    def test_p1_jsonl_roundtrip_and_cli(self):
        bursts = [P1Burst(1_000_000_000, b"\x01\x02\x03\x04", 0.0), P1Burst(1_050_000_000, b"\x05\x06", 50.0)]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p1.jsonl"
            save_p1_jsonl(p, bursts)
            loaded = load_p1_jsonl(p)
            self.assertEqual(loaded, bursts)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["siemens", "p1", "analyze", str(p), "--baud", "4800"])
            self.assertEqual(rc, 0)
            self.assertIn("Siemens P1 (FLN) Analysis", out.getvalue())


class SiemensP2Tests(unittest.TestCase):
    def test_p2_pcap_analysis_and_cli(self):
        hdr = struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 1)
        r1 = _eth_ipv4_tcp(b"\x0a\x00\x00\x10", b"\x0a\x00\x00\x20", 51000, 5033, 0x18, b"APOGEE_BLN_01")
        r2 = _eth_ipv4_tcp(b"\x0a\x00\x00\x20", b"\x0a\x00\x00\x10", 5033, 51000, 0x04, b"")
        r3 = _eth_ipv4_udp(b"\x0a\x00\x00\x20", b"\xea\x05\x06\x07", 8, 8, b"\x01\x02\x03\x04")
        raw = hdr
        for i, rec in enumerate((r1, r2, r3), start=1):
            raw += struct.pack("<IIII", i, 0, len(rec), len(rec)) + rec

        pkts = parse_p2_pcap_bytes(raw)
        self.assertEqual(len(pkts), 3)
        res = analyze_p2_packets(pkts, label="p2.pcap")
        self.assertEqual(res["summary"]["tcp_resets"], 1)
        self.assertIn("APOGEE_BLN_01", res["ascii_hints"])
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("tcp-resets", codes)
        self.assertIn("p2-multicast-heartbeat", codes)
        self.assertIn("Siemens P2 (BLN/ALN) Analysis", render_p2_text(res))

        with tempfile.TemporaryDirectory() as tmp:
            pcap_p = Path(tmp) / "p2.pcap"
            pcap_p.write_bytes(raw)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["siemens", "p2", "analyze", str(pcap_p)])
            self.assertEqual(rc, 0)
            self.assertIn("P2-Transport-Primary", out.getvalue())

    def test_scan_p2_hosts_localhost(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        t = threading.Thread(target=lambda: srv.accept()[0].close() if True else None, daemon=True)
        t.start()
        try:
            found = scan_p2_hosts(["127.0.0.1"], ports=(port,), timeout=0.5)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["open_ports"][0]["port"], port)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
