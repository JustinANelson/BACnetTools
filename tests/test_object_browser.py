"""Tests for YABE / Siemens BACnet Object Browser features:
16-level priority array, relinquish, router discovery, COV codec, inspect_object, CSV export, and Web API.
"""

import contextlib
import io
import json
import socket
import threading
import time
import unittest
import urllib.request
from unittest import mock

from bacnet_tools import bacnet, cli
from bacnet_tools.bip.client import inspect_object, write_property
from bacnet_tools.bip.live import BipDeviceController, BipLiveSession, udp_device_source
from bacnet_tools.bip.report import device_objects_csv
from bacnet_tools.device import (
    OBJ_ANALOG_VALUE,
    PROP_PRESENT_VALUE,
    PROP_PRIORITY_ARRAY,
    VirtualDevice,
    build_subscribe_cov,
    build_write_property,
)
from bacnet_tools.web import WorkbenchManager, make_server


class PriorityArrayAndCodecsTests(unittest.TestCase):
    def test_16_level_priority_override_and_relinquish(self):
        dev = VirtualDevice(instance=9600, name="Prio-Dev")
        # Default Zone_Temp_Setpoint (AV,1) is 70.0
        w8 = build_write_property(1, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 74.0, priority=8)
        dev.handle_npdu(w8)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].value, 74.0)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].active_priority(), 8)

        # Higher priority (1) preempts priority 8
        w1 = build_write_property(2, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 65.0, priority=1)
        dev.handle_npdu(w1)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].value, 65.0)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].active_priority(), 1)

        # Relinquish priority 1 -> falls back to priority 8 (74.0)
        rel1 = build_write_property(3, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 0, value_type="null", priority=1)
        dev.handle_npdu(rel1)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].value, 74.0)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].active_priority(), 8)

        # Relinquish priority 8 -> falls back to relinquish_default (70.0)
        rel8 = build_write_property(4, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 0, value_type="null", priority=8)
        dev.handle_npdu(rel8)
        self.assertEqual(dev.points[(OBJ_ANALOG_VALUE, 1)].value, 70.0)
        self.assertIsNone(dev.points[(OBJ_ANALOG_VALUE, 1)].active_priority())

        # Read PROP_PRIORITY_ARRAY directly
        raw_pa, err = dev._read_property_value(OBJ_ANALOG_VALUE, 1, PROP_PRIORITY_ARRAY)
        self.assertIsNone(err)
        self.assertEqual(len(raw_pa), 16)  # 16 x 0x00 NULL tags

    def test_router_and_cov_codecs(self):
        raw = bacnet.build_who_is_router(100)
        npdu = bacnet.parse_npdu(raw)
        self.assertEqual(npdu.network_message, 0)
        self.assertEqual(bacnet.parse_i_am_router(b"\x00\x64\x00\xc8"), [100, 200])

        cov = build_subscribe_cov(9, 1, OBJ_ANALOG_VALUE, 1, confirmed=True, lifetime_s=600)
        apdu = bacnet.parse_apdu(bacnet.parse_npdu(cov).payload)
        self.assertEqual((apdu.pdu_type, apdu.service, apdu.invoke_id), (bacnet.PDU_CONFIRMED, 5, 9))

    def test_device_objects_csv(self):
        csv_txt = device_objects_csv({
            "instance": 9600, "name": "Dev", "ip": "127.0.0.1", "port": 47808,
            "objects": [{"obj_type": 0, "type_name": "analog-input", "instance": 1, "name": "Zone_Temp", "present_value": 72.5}],
        })
        self.assertIn("device_instance,device_name", csv_txt)
        self.assertIn("Zone_Temp,72.5", csv_txt)


class ObjectBrowserUdpAndWebTests(unittest.TestCase):
    def test_inspect_override_relinquish_over_udp_and_web_api(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()

        dev = VirtualDevice(instance=9601, name="Browser-Dev")
        ctrl = BipDeviceController(dev, local_ip="127.0.0.1", local_port=port)
        sess = BipLiveSession("loopback", device=ctrl)
        sess.start(udp_device_source("127.0.0.1", port, ctrl, broadcast_ip="127.0.0.1"))

        mgr = WorkbenchManager(sess)
        srv = make_server(mgr, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and sess.snapshot()["frames"] == 0:
                time.sleep(0.03)

            # Client inspect_object
            info = inspect_object("127.0.0.1", OBJ_ANALOG_VALUE, 1, target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertEqual(info["name"], "Zone_Temp_Setpoint")
            self.assertEqual(info["unit_name"], "degF")
            self.assertEqual(len(info["priority_array"]), 16)
            self.assertIsNone(info["active_priority"])

            # Override via client at priority 8
            wp = write_property("127.0.0.1", OBJ_ANALOG_VALUE, 1, 75.5, priority=8,
                                target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertTrue(wp["ok"])

            # Inspect via Web UI API
            def post(path, body):
                req = urllib.request.Request(
                    base + path, data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json", "X-BACnet-Token": mgr.token}, method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as r:
                    return json.loads(r.read())

            insp = post("/api/ip/inspect", {"target_ip": "127.0.0.1", "port": port, "obj_type": "analog-value", "instance": 1})
            self.assertTrue(insp["ok"])
            self.assertEqual(insp["object"]["active_priority"], 8)
            self.assertEqual(insp["object"]["present_value"], 75.5)

            # Relinquish via Web UI API
            rel = post("/api/ip/relinquish", {"target_ip": "127.0.0.1", "port": port, "obj_type": "analog-value", "instance": 1, "priority": 8})
            self.assertTrue(rel["ok"])

            insp2 = post("/api/ip/inspect", {"target_ip": "127.0.0.1", "port": port, "obj_type": "analog-value", "instance": 1})
            self.assertIsNone(insp2["object"]["active_priority"])
            self.assertEqual(insp2["object"]["present_value"], 70.0)

            # /api/ports endpoint
            with urllib.request.urlopen(base + "/api/ports", timeout=3) as r:
                self.assertIn("ports", json.loads(r.read()))

            # Field-tech CLI shortcuts: set -> get -> release -> get -> points
            def run_cli(*argv):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = cli.main([str(a) for a in argv])
                return rc, out.getvalue()

            with mock.patch("time.sleep") as slept:
                code, out = run_cli("set", "127.0.0.1", "av", "1", "76.5", "--port", port, "--minutes", "2")[:2]
            self.assertEqual((code, slept.call_args_list[-1].args), (0, (120,)))
            self.assertIn("Released priority 8", out)
            self.assertEqual(run_cli("set", "127.0.0.1", "av", "1", "76.5", "--port", port)[0], 0)
            rc, val_out = run_cli("get", "127.0.0.1", "av", "1", "--port", port)
            self.assertEqual((rc, val_out.strip()), (0, "76.5"))
            self.assertEqual(run_cli("release", "127.0.0.1", "av", "1", "--port", port)[0], 0)
            rc, val_out2 = run_cli("get", "127.0.0.1", "av", "1", "--port", port)
            self.assertEqual((rc, val_out2.strip()), (0, "70.0"))
            rc, pts_out = run_cli("points", "127.0.0.1", "--device-instance", "9601", "--port", port)
            self.assertEqual(rc, 0)
            self.assertIn("Zone_Temp", pts_out)
        finally:
            srv.shutdown()
            srv.server_close()
            sess.stop()


if __name__ == "__main__":
    unittest.main()
