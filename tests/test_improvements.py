"""Tests covering the 12 BACnetTools improvements."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bacnet_tools import bacnet, cli, decode
from bacnet_tools.bip.bvlc import (
    decode_bvlc,
    encode_unicast_npdu,
)
from bacnet_tools.bip.client import (
    discover_with_meta,
    inspect_object,
    read_property,
    snapshot_controller,
    walk_device,
)
from bacnet_tools.bip.live import BipDeviceController, BipLiveSession, udp_device_source
from bacnet_tools.device import (
    OBJ_ANALOG_VALUE,
    OBJ_BINARY_VALUE,
    OBJ_MULTI_STATE_VALUE,
    PROP_ACTIVE_TEXT,
    PROP_INACTIVE_TEXT,
    PROP_PRESENT_VALUE,
    PROP_STATE_TEXT,
    SVC_READ_PROPERTY,
    BacnetPoint,
    VirtualDevice,
    encode_app_string,
    encode_ctx_close,
    encode_ctx_object_id,
    encode_ctx_open,
    encode_ctx_unsigned,
)
from bacnet_tools.mstp.live import DeviceController, LiveSession, virtual_bus_source
from bacnet_tools.mstp.mstp_node import MstpMasterNode, MstpNodeConfig
from bacnet_tools.mstp.serial_io import detect_baud
from bacnet_tools.snapshot import diff_snapshots, render_diff_text
from bacnet_tools.web import MAX_UPLOAD_BYTES, make_server


def _post_json(port: int, path: str, payload: dict) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/api/token")
        token = json.loads(conn.getresponse().read())["token"]
        headers = {"Content-Type": "application/json", "X-BACnet-Token": token}
        conn.request("POST", path, body=json.dumps(payload), headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


class VendorUnitsAndLabelsTests(unittest.TestCase):
    def test_expanded_vendor_names_and_corrections(self):
        self.assertEqual(bacnet.VENDOR_NAMES[6], "ABB")
        self.assertEqual(bacnet.VENDOR_NAMES[17], "Honeywell")
        self.assertEqual(bacnet.VENDOR_NAMES[95], "Richards-Zeta")
        self.assertEqual(bacnet.VENDOR_NAMES[335], "Schneider Electric")
        self.assertEqual(bacnet.VENDOR_NAMES[423], "Belimo")

    def test_expanded_engineering_units(self):
        self.assertEqual(bacnet.ENGINEERING_UNITS[50], "Btu/h")
        self.assertEqual(bacnet.ENGINEERING_UNITS[52], "tons")
        self.assertIn(62, bacnet.ENGINEERING_UNITS)
        self.assertIn(64, bacnet.ENGINEERING_UNITS)

    def test_state_text_property_names(self):
        self.assertEqual(decode.PROPERTIES[PROP_ACTIVE_TEXT], "active-text")
        self.assertEqual(decode.PROPERTIES[PROP_INACTIVE_TEXT], "inactive-text")
        self.assertEqual(decode.PROPERTIES[PROP_STATE_TEXT], "state-text")


class SegmentAckAndReassemblyTests(unittest.TestCase):
    def test_build_and_parse_segment_ack(self):
        pdu = bacnet.build_segment_ack(invoke_id=7, seq_num=2, window_size=4, server=False, negative=False)
        apdu = bacnet.parse_apdu(pdu)
        self.assertEqual(apdu.pdu_type, bacnet.PDU_SEGMENT_ACK)
        self.assertEqual(apdu.invoke_id, 7)
        self.assertEqual(apdu.seq_num, 2)
        self.assertEqual(apdu.window_size, 4)

    def test_segmented_complex_ack_reassembly_and_ack(self):
        # Mock UDP server returning a ReadProperty ComplexAck split into 2 segments.
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        srv.settimeout(0.2)
        port = srv.getsockname()[1]
        got_seg_acks: list[int] = []
        got_seq1 = threading.Event()
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    data, addr = srv.recvfrom(2048)
                except socket.timeout:
                    continue
                except OSError:
                    break
                bvlc = decode_bvlc(data)
                npdu = bacnet.parse_npdu(bvlc.npdu)
                apdu = bacnet.parse_apdu(npdu.payload)
                if apdu.pdu_type == bacnet.PDU_CONFIRMED:
                    # Build a full ComplexAck service payload: ReadProperty for (AV,1) present-value = "HelloWorld!"
                    svc_payload = (
                        encode_ctx_object_id(0, OBJ_ANALOG_VALUE, 1)
                        + encode_ctx_unsigned(1, PROP_PRESENT_VALUE)
                        + encode_ctx_open(3)
                        + encode_app_string("HelloWorld!")
                        + encode_ctx_close(3)
                    )
                    split = len(svc_payload) // 2
                    seg0 = (
                        bytes([(bacnet.PDU_COMPLEX_ACK << 4) | 0x0C, apdu.invoke_id, 0, 1, SVC_READ_PROPERTY])
                        + svc_payload[:split]
                    )
                    seg1 = (
                        bytes([(bacnet.PDU_COMPLEX_ACK << 4) | 0x08, apdu.invoke_id, 1, 1, SVC_READ_PROPERTY])
                        + svc_payload[split:]
                    )
                    srv.sendto(encode_unicast_npdu(bacnet.build_npdu(seg0)), addr)
                    # Wait for SegmentACK for seq 0
                    t0 = time.monotonic()
                    while time.monotonic() - t0 < 1.5:
                        try:
                            ack_raw, _ = srv.recvfrom(2048)
                        except socket.timeout:
                            continue
                        a = bacnet.parse_apdu(bacnet.parse_npdu(decode_bvlc(ack_raw).npdu).payload)
                        if a.pdu_type == bacnet.PDU_SEGMENT_ACK:
                            got_seg_acks.append(a.seq_num)
                            if a.seq_num == 0:
                                break
                    srv.sendto(encode_unicast_npdu(bacnet.build_npdu(seg1)), addr)
                elif apdu.pdu_type == bacnet.PDU_SEGMENT_ACK:
                    got_seg_acks.append(apdu.seq_num)
                    if apdu.seq_num == 1:
                        got_seq1.set()

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        try:
            res = read_property("127.0.0.1", OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, target_port=port, timeout=2.0)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["value"], "HelloWorld!")
            got_seq1.wait(timeout=1.0)
            self.assertIn(0, got_seg_acks)
            self.assertIn(1, got_seg_acks)
        finally:
            stop.set()
            th.join(timeout=2.0)
            srv.close()


class SnapshotTests(unittest.TestCase):
    def test_diff_snapshots_and_render_text(self):
        before = {
            "device": 100,
            "points": [
                {"obj_type": 2, "type_name": "analog-value", "instance": 1, "name": "Zone_SP",
                 "present_value": 70.0, "relinquish_default": 70.0, "out_of_service": False, "active_priority": None},
                {"obj_type": 5, "type_name": "binary-value", "instance": 1, "name": "Fan_Cmd",
                 "present_value": 0, "relinquish_default": 0, "out_of_service": False, "active_priority": None},
            ],
        }
        after = {
            "device": 100,
            "points": [
                {"obj_type": 2, "type_name": "analog-value", "instance": 1, "name": "Zone_SP",
                 "present_value": 72.5, "relinquish_default": 70.0, "out_of_service": False, "active_priority": 8},
                {"obj_type": 2, "type_name": "analog-value", "instance": 2, "name": "New_SP",
                 "present_value": 55.0, "relinquish_default": 55.0, "out_of_service": False, "active_priority": None},
            ],
        }
        changes = diff_snapshots(before, after)
        fields = {(c["object"], c["field"]) for c in changes}
        self.assertIn(("analog-value,1", "present_value"), fields)
        self.assertIn(("analog-value,1", "active_priority"), fields)
        self.assertIn(("binary-value,1", "removed"), fields)
        self.assertIn(("analog-value,2", "added"), fields)
        txt = render_diff_text(changes, "pre", "post")
        self.assertIn("Zone_SP", txt)
        self.assertIn("pre -> post", txt)
        self.assertIn("No differences", render_diff_text([]))

    def test_snapshot_diff_cli_end_to_end(self):
        before = {
            "device": 100,
            "points": [
                {"obj_type": 2, "type_name": "analog-value", "instance": 1, "name": "Zone_SP",
                 "present_value": 70.0, "relinquish_default": 70.0, "out_of_service": False, "active_priority": None},
            ],
        }
        after = {
            "device": 100,
            "points": [
                {"obj_type": 2, "type_name": "analog-value", "instance": 1, "name": "Zone_SP",
                 "present_value": 73.0, "relinquish_default": 70.0, "out_of_service": False, "active_priority": 8},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "before.json"
            p2 = Path(td) / "after.json"
            p1.write_text(json.dumps(before), encoding="utf-8")
            p2.write_text(json.dumps(after), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["snapshot-diff", str(p1), str(p2)])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("Zone_SP", out)
            self.assertIn("present_value", out)
            buf_j = io.StringIO()
            with contextlib.redirect_stdout(buf_j):
                rc_j = cli.main(["snapshot-diff", str(p1), str(p2), "--json"])
            self.assertEqual(rc_j, 0)
            parsed = json.loads(buf_j.getvalue())
            self.assertTrue(any(c["field"] == "active_priority" for c in parsed))


class BipImprovementsTests(unittest.TestCase):
    def setUp(self):
        pts = {
            (OBJ_BINARY_VALUE, 1): BacnetPoint(
                OBJ_BINARY_VALUE, 1, "AHU_Fan", 1, writable=True,
                active_text="Running", inactive_text="Stopped",
            ),
            (OBJ_MULTI_STATE_VALUE, 1): BacnetPoint(
                OBJ_MULTI_STATE_VALUE, 1, "Occ_Mode", 2, writable=True,
                state_text=["Unoccupied", "Occupied", "Standby"],
            ),
            (OBJ_ANALOG_VALUE, 1): BacnetPoint(
                OBJ_ANALOG_VALUE, 1, "Zone_SP", 72.0, units=64, writable=True,
            ),
        }
        self.dev = VirtualDevice(instance=5500, name="Test-VAV", vendor_id=17, vendor_name="Honeywell", points=pts)
        self.ctrl = BipDeviceController(self.dev, local_ip="127.0.0.1", local_port=0)
        self.sess = BipLiveSession("test-udp", device=self.ctrl)
        self.sess.start(udp_device_source("127.0.0.1", 0, self.ctrl, broadcast_ip="127.0.0.1"))
        deadline = time.monotonic() + 2.0
        while self.ctrl.local_port == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.port = self.ctrl.local_port

    def tearDown(self):
        self.sess.stop()

    def test_wildcard_walk_and_display_labels_and_snapshot(self):
        # Wildcard walk (device_instance=None -> queries Device,4194303)
        walked = walk_device("127.0.0.1", device_instance=None, target_port=self.port, timeout=2.0)
        self.assertEqual(walked["instance"], 5500)
        self.assertEqual(walked["name"], "Test-VAV")
        self.assertEqual(walked["vendor_name"], "Honeywell")
        self.assertEqual(len(walked["objects"]), 3)

        bv = inspect_object("127.0.0.1", OBJ_BINARY_VALUE, 1, target_port=self.port, timeout=2.0)
        self.assertEqual(bv["display_value"], "Running (1)")

        msv = inspect_object("127.0.0.1", OBJ_MULTI_STATE_VALUE, 1, target_port=self.port, timeout=2.0)
        self.assertEqual(msv["display_value"], "Occupied (2)")

        snap = snapshot_controller("127.0.0.1", target_port=self.port, timeout=2.0)
        self.assertEqual(snap["device_instance"], 5500)
        self.assertEqual(len(snap["points"]), 3)
        self.assertEqual(diff_snapshots(snap, snap), [])

    def test_discover_with_meta_returns_tuple(self):
        devs, fallback = discover_with_meta(
            bind_ip="127.0.0.1", port=0, broadcast_ip="127.0.0.1",
            target_port=self.port, timeout=0.6,
        )
        self.assertIsInstance(fallback, bool)
        self.assertTrue(any(d["instance"] == 5500 for d in devs), devs)


class MstpBrowserAndUploadGuardTests(unittest.TestCase):
    def test_detect_baud_includes_4800_and_p1_candidate(self):
        class FakeSer:
            def __init__(self, port, baud, timeout=0.1):
                self.baud = baud
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                return False
            def read(self, n):
                time.sleep(0.01)
                return b"\x02\x10\x20\x03" * 4 if self.baud == 4800 else b""

        with mock.patch("bacnet_tools.mstp.serial_io.open_serial_port", FakeSer):
            ranked = detect_baud("FAKE", sample_s=0.05)
        by_baud = {r["baud"]: r for r in ranked}
        self.assertIn(4800, by_baud)
        self.assertTrue(by_baud[4800]["p1_candidate"])

    def test_mstp_sync_browser_and_web_api(self):
        dev = VirtualDevice(instance=9001, name="MSTP-Self")
        ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=1, max_master=5, npoll=1), dev))
        peer_dev = VirtualDevice(
            instance=1002,
            name="VAV-02",
            vendor_id=7,
            vendor_name="Siemens",
            model_name="DXR2",
            points={
                (0, 1): BacnetPoint(0, 1, "Room_Temp", 71.8, units=64, writable=False),
                (2, 1): BacnetPoint(2, 1, "Zone_SP", 72.0, units=64, writable=True),
            },
        )
        peer_node = MstpMasterNode(MstpNodeConfig(ts=2, max_master=5, npoll=1), peer_dev)
        sess = LiveSession("vbus", 38400, device=ctrl)
        sess.start(virtual_bus_source(ctrl, peers=[peer_node], tick_s=0.001))
        srv = make_server(sess, "127.0.0.1", 0)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            # Wait for virtual peers to join token ring (deterministic bounded poll)
            deadline = time.monotonic() + 8.0
            devs = []
            while time.monotonic() < deadline and not devs:
                devs = ctrl.discover_devices(timeout=0.5)
                if not devs:
                    time.sleep(0.05)
            self.assertTrue(len(devs) >= 1, "expected at least one virtual MS/TP peer")
            peer = devs[0]
            walked = ctrl.walk_peer(peer["mac"], device_instance=peer["instance"], timeout=3.0)
            self.assertEqual(walked["instance"], peer["instance"])
            self.assertTrue(len(walked["objects"]) >= 1)

            st, body = _post_json(port, "/api/mstp/walk", {"dst": peer["mac"], "device_instance": peer["instance"]})
            self.assertEqual(st, 200)
            self.assertTrue(body["ok"])

            obj0 = walked["objects"][0]
            st, ibody = _post_json(port, "/api/mstp/inspect", {
                "dst": peer["mac"], "obj_type": obj0["obj_type"], "instance": obj0["instance"],
            })
            self.assertEqual(st, 200)
            self.assertTrue(ibody["ok"])
            self.assertEqual(ibody["object"]["instance"], obj0["instance"])

            # Verify 100 MB upload guard returns HTTP 413 without buffering payload.
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.putrequest("POST", "/api/analyze/upload?baud=38400")
                conn.putheader("Content-Length", str(MAX_UPLOAD_BYTES + 1))
                conn.putheader("Content-Type", "application/octet-stream")
                conn.putheader("X-BACnet-Token", srv.workbench_mgr.token)
                conn.endheaders()
                resp = conn.getresponse()
                err = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 413)
                self.assertIn("limit", err["error"])
            finally:
                conn.close()
        finally:
            srv.shutdown()
            srv.server_close()
            sess.stop()


if __name__ == "__main__":
    unittest.main()
