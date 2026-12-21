"""Tests for expanded vendors, BVLC admin codecs, extended APDUs, WPM, and deep diagnostics."""

import unittest

from bacnet_tools import bacnet, vendors
from bacnet_tools.bip.analysis import BipAnalysisConfig, analyze_bip
from bacnet_tools.bip.bvlc import (
    DELETE_FDT_ENTRY,
    WRITE_BDT,
    decode_bvlc,
    encode_broadcast_npdu,
    encode_delete_fdt_entry,
    encode_write_bdt,
)
from bacnet_tools.device import (
    OBJ_ANALOG_VALUE,
    OBJ_BINARY_VALUE,
    PROP_PRESENT_VALUE,
    BacnetPoint,
    VirtualDevice,
    build_acknowledge_alarm,
    build_device_comm_control,
    build_get_alarm_summary,
    build_get_event_information,
    build_read_range,
    build_reinitialize_device,
    build_who_is,
    build_write_property_multiple,
    decode_calendar_value,
    decode_cov_notification,
    decode_event_summary,
    decode_read_range_ack,
    decode_schedule_value,
    encode_app_bitstring,
    encode_app_enum,
    encode_app_object_id,
    encode_app_real,
    encode_ctx_close,
    encode_ctx_object_id,
    encode_ctx_open,
    encode_ctx_unsigned,
)
from bacnet_tools.mstp.analysis import analyze
from bacnet_tools.mstp.sim import SimConfig, SimNode, simulate


class VendorRegistryTests(unittest.TestCase):
    def test_expanded_vendor_registry_preserves_originals(self):
        self.assertGreaterEqual(len(vendors.VENDOR_NAMES), 180)
        self.assertEqual(bacnet.VENDOR_NAMES[7], "Siemens")
        self.assertEqual(bacnet.VENDOR_NAMES[2], "Trane")
        self.assertEqual(bacnet.VENDOR_NAMES[5], "Johnson Controls")
        self.assertEqual(bacnet.VENDOR_NAMES[129], "Distech Controls")
        self.assertIs(bacnet.VENDOR_NAMES, vendors.VENDOR_NAMES)


class BvlcAdminCodecTests(unittest.TestCase):
    def test_write_bdt_round_trip(self):
        entries = [
            {"ip": "192.168.10.2", "port": 47808, "mask": "255.255.255.255"},
            {"ip": "192.168.20.2", "port": 47808, "mask": "255.255.255.0"},
        ]
        raw = encode_write_bdt(entries)
        pkt = decode_bvlc(raw)
        self.assertIsNotNone(pkt)
        self.assertTrue(pkt.bvlc_ok)
        self.assertEqual(pkt.bvlc_function, WRITE_BDT)
        self.assertEqual(pkt.bvlc_detail["bdt_entries"], entries)

    def test_delete_fdt_entry_round_trip(self):
        raw = encode_delete_fdt_entry("10.0.0.55", 47808)
        pkt = decode_bvlc(raw)
        self.assertIsNotNone(pkt)
        self.assertTrue(pkt.bvlc_ok)
        self.assertEqual(pkt.bvlc_function, DELETE_FDT_ENTRY)
        self.assertEqual(pkt.bvlc_detail, {"delete_ip": "10.0.0.55", "delete_port": 47808})


class ExtendedApduTests(unittest.TestCase):
    def test_wpm_round_trip_on_virtual_device(self):
        dev = VirtualDevice(
            instance=1234,
            name="Test-VAV",
            points={
                (OBJ_ANALOG_VALUE, 1): BacnetPoint(OBJ_ANALOG_VALUE, 1, "SP1", 70.0, writable=True),
                (OBJ_BINARY_VALUE, 1): BacnetPoint(OBJ_BINARY_VALUE, 1, "Occ", 0, writable=True),
            },
        )
        npdu = build_write_property_multiple(
            [
                (OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 73.5, "real", 8),
                (OBJ_BINARY_VALUE, 1, PROP_PRESENT_VALUE, 1, "enum", 8),
            ],
            invoke_id=7,
        )
        res = dev.handle_npdu(npdu, src_addr=5)
        self.assertIsNotNone(res)
        _, reply = res
        apdu = bacnet.parse_apdu(bacnet.parse_npdu(reply).payload)
        self.assertEqual(apdu.pdu_type, bacnet.PDU_SIMPLE_ACK)
        self.assertEqual(apdu.service, 16)
        self.assertAlmostEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].value, 73.5, places=3)
        self.assertEqual(dev.points[(OBJ_BINARY_VALUE, 1)].value, 1)

    def test_builders_produce_valid_confirmed_apdus(self):
        for npdu, expected_svc in [
            (build_read_range(20, 1, 131, invoke_id=2), 26),
            (build_get_event_information(invoke_id=3), 29),
            (build_get_alarm_summary(invoke_id=4), 3),
            (build_acknowledge_alarm(1, 0, 1, 2, "op", invoke_id=5), 0),
            (build_reinitialize_device(1, invoke_id=6, password="secret"), 20),
            (build_device_comm_control(1, invoke_id=7, time_duration=60), 17),
        ]:
            parsed = bacnet.parse_npdu(npdu)
            self.assertIsNotNone(parsed)
            apdu = bacnet.parse_apdu(parsed.payload)
            self.assertEqual(apdu.pdu_type, bacnet.PDU_CONFIRMED)
            self.assertEqual(apdu.service, expected_svc)

    def test_cov_notification_decoder(self):
        body = (
            encode_ctx_unsigned(0, 42)
            + encode_ctx_object_id(1, 8, 1001)
            + encode_ctx_object_id(2, 0, 1)
            + encode_ctx_unsigned(3, 120)
            + encode_ctx_open(4)
            + encode_ctx_unsigned(0, 85) + encode_ctx_open(2) + encode_app_real(72.5) + encode_ctx_close(2)
            + encode_ctx_close(4)
        )
        ev = decode_cov_notification(body)
        self.assertEqual(ev["process_id"], 42)
        self.assertEqual(ev["device_instance"], 1001)
        self.assertEqual(ev["object"], "analog-input,1")
        self.assertEqual(ev["time_remaining"], 120)
        self.assertAlmostEqual(ev["values"][85], 72.5, places=3)

    def test_read_range_ack_decoder(self):
        body = (
            encode_ctx_object_id(0, 20, 1)
            + encode_ctx_unsigned(1, 131)
            + bytes([0x3A, 0x05, 0xC0])  # ctx tag 3, 2 bytes: unused=5, bits=first|last
            + encode_ctx_unsigned(4, 2)
            + encode_ctx_open(5) + encode_app_real(70.0) + encode_app_real(71.5) + encode_ctx_close(5)
        )
        res = decode_read_range_ack(body)
        self.assertEqual(res["item_count"], 2)
        self.assertIn("first_item", res["result_flags"])
        self.assertEqual(len(res["items"]), 2)

    def test_event_summary_decoder(self):
        body = encode_app_object_id(0, 1) + encode_app_enum(3) + encode_app_bitstring((True, False, False))
        alarms = decode_event_summary(body)
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["object"], "analog-input,1")
        self.assertEqual(alarms[0]["event_state"], "high-limit")
        self.assertTrue(alarms[0]["acknowledged"]["to_offnormal"])

    def test_schedule_and_calendar_decoders(self):
        day = encode_ctx_open(0) + bytes([0xB4, 8, 0, 0, 0]) + encode_app_real(72.0) + encode_ctx_close(0)
        sched = decode_schedule_value(day)
        self.assertEqual(len(sched["monday"]), 1)
        self.assertEqual(sched["monday"][0]["time"], "08:00:00.00")
        self.assertAlmostEqual(sched["monday"][0]["value"], 72.0, places=3)

        cal_raw = bytes([0x0C, 126, 12, 25, 5])  # ctx tag 0, len 4 Date: 2026-12-25
        cal = decode_calendar_value(cal_raw)
        self.assertEqual(cal[0]["type"], "date")
        self.assertEqual(cal[0]["year"], 2026)
        self.assertEqual(cal[0]["month"], 12)
        self.assertEqual(cal[0]["day"], 25)


class DeepDiagnosticsTests(unittest.TestCase):
    def test_mstp_max_master_waste_finding(self):
        nodes = [SimNode(1), SimNode(2), SimNode(3)]
        frames = simulate(SimConfig(nodes=nodes, duration_s=60, max_master=127, npoll=2))
        r = analyze(frames)
        codes = {f["code"] for f in r["findings"]}
        self.assertIn("max-master-waste", codes)

    def test_bip_who_is_storm_finding(self):
        raw = encode_broadcast_npdu(build_who_is())
        pkts = [
            decode_bvlc(raw, ts_ns=i * 100_000_000, src_ip="192.168.10.99", dst_ip="255.255.255.255")
            for i in range(40)
        ]
        res = analyze_bip(pkts, BipAnalysisConfig())
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("who-is-storm", codes)
        storm = next(f for f in res["findings"] if f["code"] == "who-is-storm")
        self.assertIn("192.168.10.99", storm["nodes"])


if __name__ == "__main__":
    unittest.main()
