"""Tests for non-admin doctor, serial_io, expanded BACnet services (RPM/Who-Has/TimeSync/poll), and zipapp build."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from bacnet_tools import bacnet
from bacnet_tools.bip.client import poll_point, read_property_multiple
from bacnet_tools.bip.live import BipDeviceController, BipLiveSession, udp_device_source
from bacnet_tools.device import (
    OBJ_ANALOG_INPUT,
    OBJ_ANALOG_VALUE,
    PROP_OBJECT_NAME,
    PROP_PRESENT_VALUE,
    VirtualDevice,
    build_read_property_multiple,
    build_time_sync,
    build_who_has,
    decode_rpm_ack,
)
from bacnet_tools.doctor import list_network_interfaces, render_doctor_text, run_doctor
from bacnet_tools.mstp.serial_io import list_serial_ports


class DoctorAndSerialTests(unittest.TestCase):
    def test_doctor_returns_json_and_recommendations(self):
        info = run_doctor()
        json.dumps(info)
        self.assertIn("platform", info)
        self.assertIn("serial", info)
        self.assertIn("network", info)
        self.assertTrue(info["network"]["http_loopback_ok"])
        txt = render_doctor_text(info)
        self.assertIn("BACnetTools System & Non-Admin Doctor", txt)

    def test_list_serial_ports_returns_list(self):
        ports = list_serial_ports()
        self.assertIsInstance(ports, list)

    def test_list_network_interfaces_schema(self):
        ifaces = list_network_interfaces()
        self.assertIsInstance(ifaces, list)
        for nic in ifaces:
            self.assertIn("ip", nic)
            self.assertIn("cidr", nic)
            self.assertIn("broadcast", nic)
            self.assertIn("apipa", nic)


class ExpandedBacnetServicesTests(unittest.TestCase):
    def test_rpm_codec_roundtrip_with_virtual_device(self):
        dev = VirtualDevice(instance=9500, name="RPM-Dev")
        req_npdu = build_read_property_multiple(
            7, [(OBJ_ANALOG_INPUT, 1, [PROP_OBJECT_NAME, PROP_PRESENT_VALUE])]
        )
        res = dev.handle_npdu(req_npdu)
        self.assertIsNotNone(res)
        _, rep_npdu = res
        apdu = bacnet.parse_apdu(bacnet.parse_npdu(rep_npdu).payload)
        objs = decode_rpm_ack(apdu)
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]["object"], "analog-input,1")
        props = {p["property"]: p["value"] for p in objs[0]["properties"]}
        self.assertEqual(props[PROP_OBJECT_NAME], "Zone_Temp")
        self.assertEqual(props[PROP_PRESENT_VALUE], 72.5)

    def test_who_has_and_time_sync_codecs(self):
        wh_name = build_who_has(obj_name="Zone_Temp")
        npdu = bacnet.parse_npdu(wh_name)
        apdu = bacnet.parse_apdu(npdu.payload)
        self.assertEqual((apdu.pdu_type, apdu.service), (bacnet.PDU_UNCONFIRMED, 7))

        ts = build_time_sync(2026, 12, 18, 5, 11, 30, 0, utc=True)
        apdu_ts = bacnet.parse_apdu(bacnet.parse_npdu(ts).payload)
        self.assertEqual((apdu_ts.pdu_type, apdu_ts.service), (bacnet.PDU_UNCONFIRMED, 9))

    def test_udp_loopback_rpm_and_poll(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()

        dev = VirtualDevice(instance=9501, name="RPM-Loopback")
        ctrl = BipDeviceController(dev, local_ip="127.0.0.1", local_port=port)
        sess = BipLiveSession("loopback", device=ctrl)
        sess.start(udp_device_source("127.0.0.1", port, ctrl, broadcast_ip="127.0.0.1"))
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and sess.snapshot()["frames"] == 0:
                time.sleep(0.03)

            rpm = read_property_multiple(
                "127.0.0.1",
                [(OBJ_ANALOG_INPUT, 1, [PROP_OBJECT_NAME, PROP_PRESENT_VALUE]),
                 (OBJ_ANALOG_VALUE, 1, [PROP_PRESENT_VALUE])],
                target_port=port, bind_ip="127.0.0.1", timeout=1.0,
            )
            self.assertTrue(rpm["ok"])
            self.assertEqual(len(rpm["objects"]), 2)

            polled = poll_point(
                "127.0.0.1", OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE,
                count=2, interval_s=0.05, target_port=port, bind_ip="127.0.0.1", timeout=1.0,
            )
            self.assertEqual(polled["timeouts"], 0)
            self.assertEqual(len(polled["samples"]), 2)
            self.assertIsNotNone(polled["rtt_ms"]["mean"])
        finally:
            sess.stop()


class PortableZipappTests(unittest.TestCase):
    def test_build_portable_zipapp_runs_help(self):
        root = Path(__file__).resolve().parent.parent
        script = root / "scripts" / "build_portable.py"
        with tempfile.TemporaryDirectory() as tmp:
            out_pyz = Path(tmp) / "bacnet-tools.pyz"
            res = subprocess.run(
                [sys.executable, str(script), "--out", str(out_pyz)],
                cwd=root, capture_output=True, text=True, check=True,
            )
            self.assertTrue(out_pyz.exists(), res.stdout)
            help_res = subprocess.run(
                [sys.executable, str(out_pyz), "--help"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("bacnet_tools", help_res.stdout)
            smoke = subprocess.run(
                [sys.executable, str(root / "scripts" / "smoke_portable.py"), sys.executable, str(out_pyz)],
                capture_output=True, text=True,
            )
            self.assertEqual(smoke.returncode, 0, smoke.stdout + smoke.stderr)
            self.assertIn("/app.js: ok", smoke.stdout)

    def test_embedded_bundle_is_zipped_with_its_launcher(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            embed = Path(tmp) / "embed.zip"
            with zipfile.ZipFile(embed, "w") as zf:
                zf.writestr("python.exe", b"stub")
            subprocess.run(
                [sys.executable, str(root / "scripts" / "build_portable.py"), "--out", str(Path(tmp) / "b.pyz"),
                 "--embed-python", str(embed), "--bundle-dir", str(Path(tmp) / "BACnetTools-Portable")],
                capture_output=True, text=True, check=True,
            )
            with zipfile.ZipFile(Path(tmp) / "BACnetTools-Portable-win64.zip") as zf:
                self.assertLessEqual({f"BACnetTools-Portable/{n}" for n in ("python.exe", "bacnet-tools.pyz", "BACnetTools.bat")},
                                     set(zf.namelist()))
                launcher = zf.read("BACnetTools-Portable/BACnetTools.bat")
            self.assertNotIn(b"\r\r\n", launcher)
            self.assertIn(b"ui --open\r\n", launcher)


if __name__ == "__main__":
    unittest.main()
