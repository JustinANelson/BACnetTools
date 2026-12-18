"""Unit tests for BACnet/IP BVLC codec, routed NPDU builder, decode_bip, and BipTrafficLog."""

import struct
import unittest

from bacnet_tools import bacnet
from bacnet_tools.bip import bvlc
from bacnet_tools.bip.monitor import BipTrafficLog
from bacnet_tools.decode import decode_bip
from bacnet_tools.device import build_read_property


class BvlcCodecTests(unittest.TestCase):
    def test_all_bvlc_functions_roundtrip(self):
        npdu = bacnet.encode_who_is()

        for fn, raw in [
            (bvlc.BVLC_RESULT, bvlc.encode_bvlc_result(0x0030)),
            (bvlc.READ_BDT, bvlc.encode_read_bdt()),
            (bvlc.READ_FDT, bvlc.encode_read_fdt()),
            (bvlc.REGISTER_FOREIGN_DEVICE, bvlc.encode_register_foreign_device(120)),
            (bvlc.ORIGINAL_UNICAST_NPDU, bvlc.encode_unicast_npdu(npdu)),
            (bvlc.ORIGINAL_BROADCAST_NPDU, bvlc.encode_broadcast_npdu(npdu)),
            (bvlc.DISTRIBUTE_BROADCAST_TO_NETWORK, bvlc.encode_distribute_broadcast(npdu)),
            (bvlc.FORWARDED_NPDU, bvlc.encode_forwarded_npdu("192.168.1.50", 47808, npdu)),
        ]:
            pkt = bvlc.decode_bvlc(raw, ts_ns=1_000_000, src_ip="10.0.0.1", dst_ip="10.0.0.2")
            self.assertIsNotNone(pkt)
            self.assertTrue(pkt.bvlc_ok, f"fn={fn}")
            self.assertEqual(pkt.bvlc_function, fn)

        # Write-BDT / Read-BDT-Ack / Read-FDT-Ack / Delete-FDT-Entry
        bdt_entry = bytes([192, 168, 1, 2]) + struct.pack(">H", 47808) + bytes([255, 255, 255, 0])
        for fn in (bvlc.WRITE_BDT, bvlc.READ_BDT_ACK):
            raw = bytes([0x81, fn, 0, 14]) + bdt_entry
            pkt = bvlc.decode_bvlc(raw)
            self.assertTrue(pkt.bvlc_ok)
            self.assertEqual(pkt.bvlc_detail["bdt_entries"][0]["ip"], "192.168.1.2")

        fdt_entry = bytes([10, 1, 2, 3]) + struct.pack(">HHH", 47808, 60, 45)
        pkt_fdt = bvlc.decode_bvlc(bytes([0x81, bvlc.READ_FDT_ACK, 0, 14]) + fdt_entry)
        self.assertTrue(pkt_fdt.bvlc_ok)
        self.assertEqual(pkt_fdt.bvlc_detail["fdt_entries"][0]["remaining"], 45)

        del_raw = bytes([0x81, bvlc.DELETE_FDT_ENTRY, 0, 10]) + bytes([10, 1, 2, 3]) + struct.pack(">H", 47808)
        pkt_del = bvlc.decode_bvlc(del_raw)
        self.assertTrue(pkt_del.bvlc_ok)
        self.assertEqual(pkt_del.bvlc_detail["delete_ip"], "10.1.2.3")

    def test_malformed_bvlc_flagged_not_raised(self):
        self.assertIsNone(bvlc.decode_bvlc(b"\x82\x0a\x00\x04"))
        bad_len = bvlc.decode_bvlc(b"\x81\x0a\x00\xff\x01\x00")
        self.assertIsNotNone(bad_len)
        self.assertFalse(bad_len.bvlc_ok)
        bad_fn = bvlc.decode_bvlc(b"\x81\x7f\x00\x04")
        self.assertIsNotNone(bad_fn)
        self.assertFalse(bad_fn.bvlc_ok)


class RoutedNpduTests(unittest.TestCase):
    def test_build_and_reroute_npdu_dadr_sadr(self):
        raw = bacnet.build_npdu(
            b"\x10\x08", expecting_reply=True, dnet=100, dadr=b"\x0c", snet=200, sadr=b"\x01\x02", hop_count=128
        )
        npdu = bacnet.parse_npdu(raw)
        self.assertIsNotNone(npdu)
        self.assertTrue(npdu.expecting_reply)
        self.assertEqual(npdu.dnet, 100)
        self.assertEqual(npdu.dadr, b"\x0c")
        self.assertEqual(npdu.snet, 200)
        self.assertEqual(npdu.sadr, b"\x01\x02")
        self.assertEqual(npdu.payload, b"\x10\x08")

        routed = build_read_property(5, 0, 1, 85, dnet=300, dadr=b"\x15")
        npdu2 = bacnet.parse_npdu(routed)
        self.assertEqual(npdu2.dnet, 300)
        self.assertEqual(npdu2.dadr, b"\x15")


class DecodeAndTrafficLogTests(unittest.TestCase):
    def test_decode_bip_and_traffic_log(self):
        log = BipTrafficLog(vendor_names={7: "Siemens"})
        p1 = bvlc.decode_bvlc(
            bvlc.encode_forwarded_npdu("192.168.1.10", 47808, bacnet.encode_i_am(2001, 7)),
            ts_ns=1_000_000_000, src_ip="192.168.1.2", dst_ip="192.168.1.255",
        )
        p2 = bvlc.decode_bvlc(
            bvlc.encode_unicast_npdu(build_read_property(1, 0, 1, 85)),
            ts_ns=1_500_000_000, src_ip="192.168.1.5", dst_ip="192.168.1.10",
        )
        p3 = bvlc.decode_bvlc(
            bvlc.encode_bvlc_result(0x0030),
            ts_ns=2_000_000_000, src_ip="192.168.1.2", dst_ip="192.168.1.99",
        )
        e1 = log.add(p1)
        e2 = log.add(p2)
        e3 = log.add(p3)
        self.assertIn("from 192.168.1.10:47808", e1["info"])
        self.assertIn("Siemens", e1["info"])
        self.assertIn("ReadProperty request #1", e2["info"])
        self.assertTrue(e3["error_flag"])

        snap = log.snapshot()
        self.assertEqual(snap["protocol"], "bacnet-ip")
        self.assertEqual(snap["frames"], 3)
        self.assertEqual(len(snap["nodes"]), 3)
        self.assertGreater(snap["kbps"], 0)
        d_raw = decode_bip(p3)
        self.assertIn("Register-Foreign-Device NAK", d_raw["info"])


if __name__ == "__main__":
    unittest.main()
