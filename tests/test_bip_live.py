"""Integration tests for BACnet/IP live controller, UDP loopback client/device, web UI, and CLI."""

import contextlib
import io
import json
import socket
import time
import unittest
import urllib.request

from bacnet_tools import cli
from bacnet_tools.bip.client import discover, read_property, walk_device, write_property
from bacnet_tools.bip.live import (
    BipDeviceController,
    BipLiveSession,
    udp_device_source,
    virtual_lan_source,
)
from bacnet_tools.device import OBJ_ANALOG_INPUT, OBJ_ANALOG_VALUE, PROP_OBJECT_NAME, PROP_PRESENT_VALUE, VirtualDevice
from bacnet_tools.web import make_server


def _wait_until(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.03)
    return False


class BipLiveAndWebTests(unittest.TestCase):
    def test_virtual_lan_and_web_server(self):
        ctrl = BipDeviceController(VirtualDevice(instance=9100, name="BIP-Test"), local_ip="127.0.0.1", local_port=47808)
        session = BipLiveSession("virtual-lan", device=ctrl)
        session.start(virtual_lan_source(ctrl))
        srv = make_server(session, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        import threading
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        try:
            self.assertTrue(_wait_until(lambda: session.snapshot()["frames"] >= 2))
            ctrl.send_who_is()
            ctrl.send_read_property("10.0.0.11", OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE)
            ctrl.send_write_property("10.0.0.11", OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 58.5)
            self.assertTrue(_wait_until(lambda: len(ctrl.status()["responses"]) >= 2))
            resps = ctrl.status()["responses"]
            self.assertTrue(any(r.get("ok") and isinstance(r.get("value"), float) and abs(r["value"] - 55.4) < 1e-4 for r in resps))

            with urllib.request.urlopen(base + "/api/state", timeout=3) as r:
                st = json.loads(r.read())
                self.assertEqual(st["protocol"], "bacnet-ip")
            with urllib.request.urlopen(base + "/api/export.pcap", timeout=3) as r:
                pcap_bytes = r.read()
                self.assertGreater(len(pcap_bytes), 24)
            with urllib.request.urlopen(base + "/api/analyze", timeout=3) as r:
                an = json.loads(r.read())
                self.assertEqual(an["protocol"], "bacnet-ip")
        finally:
            srv.shutdown()
            srv.server_close()
            session.stop()

    def test_udp_loopback_device_and_client(self):
        # Reserve an ephemeral UDP port on 127.0.0.1
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()

        dev = VirtualDevice(instance=9222, name="Loopback-Dev")
        ctrl = BipDeviceController(dev, local_ip="127.0.0.1", local_port=port)
        session = BipLiveSession(f"udp-device@127.0.0.1:{port}", device=ctrl)
        session.start(udp_device_source("127.0.0.1", port, ctrl, broadcast_ip="127.0.0.1"))
        try:
            self.assertTrue(_wait_until(lambda: session.snapshot()["frames"] >= 1))
            devs = discover(bind_ip="127.0.0.1", port=0, broadcast_ip="127.0.0.1", target_port=port, timeout=0.6)
            self.assertEqual(len(devs), 1)
            self.assertEqual(devs[0]["instance"], 9222)

            rp = read_property("127.0.0.1", OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE,
                               target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertTrue(rp["ok"])
            self.assertEqual(rp["value"], 72.5)

            wp = write_property("127.0.0.1", OBJ_ANALOG_VALUE, 1, 68.5,
                                target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertTrue(wp["ok"])

            rp2 = read_property("127.0.0.1", OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE,
                                target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertEqual(rp2["value"], 68.5)

            walked = walk_device("127.0.0.1", device_instance=9222, target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertEqual(walked["name"], "Loopback-Dev")
            self.assertGreaterEqual(len(walked["objects"]), 8)

            nm = read_property("127.0.0.1", OBJ_ANALOG_INPUT, 1, PROP_OBJECT_NAME,
                               target_port=port, bind_ip="127.0.0.1", timeout=1.0)
            self.assertEqual(nm["value"], "Zone_Temp")
        finally:
            session.stop()

    def test_cli_ip_device_headless_sim_peers(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["ip", "device", "--sim-peers", "--headless", "--duration", "0.25"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
