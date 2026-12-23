"""Tests for VirtualDevice, MstpMasterNode state machine, virtual bus, web API, and device CLI."""

import contextlib
import io
import json
import threading
import time
import unittest
import urllib.request
from collections import deque

from bacnet_tools import bacnet, cli
from bacnet_tools.decode import decode
from bacnet_tools.device import (
    OBJ_ANALOG_INPUT,
    OBJ_ANALOG_VALUE,
    OBJ_BINARY_OUTPUT,
    OBJ_DEVICE,
    OBJ_MULTI_STATE_VALUE,
    PROP_OBJECT_LIST,
    PROP_OBJECT_NAME,
    PROP_PRESENT_VALUE,
    PROP_VENDOR_IDENTIFIER,
    VirtualDevice,
    build_read_property,
    build_who_is,
    build_write_property,
    decode_client_response,
    encode_ctx_close,
    encode_ctx_object_id,
    encode_ctx_open,
    encode_ctx_unsigned,
)
from bacnet_tools.mstp.frames import (
    BROADCAST,
    DATA_EXPECTING_REPLY,
    DATA_NOT_EXPECTING_REPLY,
    POLL_FOR_MASTER,
    REPLY_POSTPONED,
    TOKEN,
    build_frame,
    decode_frame,
)
from bacnet_tools.mstp.live import DeviceController, LiveSession, virtual_bus_source
from bacnet_tools.mstp.mstp_node import MstpMasterNode, MstpNodeConfig
from bacnet_tools.web import make_server


def _handle(dev: VirtualDevice, payload: bytes, src: int = 5):
    npdu = bacnet.parse_npdu(payload)
    apdu = bacnet.parse_apdu(npdu.payload)
    return dev.handle_npdu_apdu(npdu, apdu, src)


class VirtualDeviceTests(unittest.TestCase):
    def setUp(self):
        self.dev = VirtualDevice(instance=9120, name="Laptop-Test", vendor_id=7)

    def test_who_is_all_and_ranged(self):
        res = _handle(self.dev, build_who_is())
        self.assertIsNotNone(res)
        self.assertEqual((res[0], res[1]), (DATA_NOT_EXPECTING_REPLY, BROADCAST))
        iam = bacnet.parse_i_am(bacnet.parse_apdu(bacnet.parse_npdu(res[2]).payload).body)
        self.assertEqual((iam["instance"], iam["vendor_id"]), (9120, 7))

        self.assertIsNone(_handle(self.dev, build_who_is(1, 100)))
        self.assertIsNotNone(_handle(self.dev, build_who_is(9000, 9200)))

    def test_read_property_device_and_points(self):
        # Read Device object-name
        r_name = _handle(self.dev, build_read_property(1, OBJ_DEVICE, 9120, PROP_OBJECT_NAME))
        ack = decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_name[2]).payload), 120)
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["value"], "Laptop-Test")

        # Read Device object-list count (index 0) and element 1
        r_cnt = _handle(self.dev, build_read_property(2, OBJ_DEVICE, 9120, PROP_OBJECT_LIST, array_index=0))
        ack_cnt = decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_cnt[2]).payload), 120)
        self.assertEqual(ack_cnt["value"], 9)  # device + 8 default points

        # Read AI:1 present-value
        r_ai = _handle(self.dev, build_read_property(3, OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE))
        ack_ai = decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_ai[2]).payload), 120)
        self.assertAlmostEqual(ack_ai["value"], 72.5, places=3)

        # Unknown object returns Error
        r_err = _handle(self.dev, build_read_property(4, OBJ_ANALOG_INPUT, 99, PROP_PRESENT_VALUE))
        err = decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_err[2]).payload), 120)
        self.assertFalse(err["ok"])
        self.assertEqual(err["pdu"], "Error")

    def test_write_property_writable_and_readonly(self):
        # Write AV:1 -> SimpleAck & updated value
        r_wr = _handle(self.dev, build_write_property(10, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 68.5))
        ack = decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_wr[2]).payload), 120)
        self.assertTrue(ack["ok"])
        self.assertAlmostEqual(self.dev.points[(OBJ_ANALOG_VALUE, 1)].value, 68.5)

        # Write BO:1 & MSV:1
        r_bo = _handle(self.dev, build_write_property(11, OBJ_BINARY_OUTPUT, 1, PROP_PRESENT_VALUE, 0))
        self.assertTrue(decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_bo[2]).payload), 120)["ok"])
        self.assertEqual(self.dev.points[(OBJ_BINARY_OUTPUT, 1)].value, 0)

        r_msv = _handle(self.dev, build_write_property(12, OBJ_MULTI_STATE_VALUE, 1, PROP_PRESENT_VALUE, 3))
        self.assertTrue(decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_msv[2]).payload), 120)["ok"])
        self.assertEqual(self.dev.points[(OBJ_MULTI_STATE_VALUE, 1)].value, 3)

        # AI:1 is read-only unless out_of_service is True
        r_ro = _handle(self.dev, build_write_property(13, OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE, 80.0))
        self.assertFalse(decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_ro[2]).payload), 120)["ok"])
        self.dev.set_point(OBJ_ANALOG_INPUT, 1, out_of_service=True)
        r_oos = _handle(self.dev, build_write_property(14, OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE, 80.0))
        self.assertTrue(decode_client_response(bacnet.parse_apdu(bacnet.parse_npdu(r_oos[2]).payload), 120)["ok"])
        self.assertAlmostEqual(self.dev.points[(OBJ_ANALOG_INPUT, 1)].value, 80.0)

    def test_read_property_multiple(self):
        body = (
            encode_ctx_object_id(0, OBJ_DEVICE, 9120)
            + encode_ctx_open(1)
            + encode_ctx_unsigned(0, PROP_VENDOR_IDENTIFIER)
            + encode_ctx_close(1)
            + encode_ctx_object_id(0, OBJ_ANALOG_INPUT, 1)
            + encode_ctx_open(1)
            + encode_ctx_unsigned(0, PROP_PRESENT_VALUE)
            + encode_ctx_close(1)
        )
        req = b"\x01\x04\x00\x05\x07\x0e" + body
        res = _handle(self.dev, req)
        decoded = decode(decode_frame(build_frame(DATA_NOT_EXPECTING_REPLY, 5, 120, res[2])))
        self.assertEqual(decoded["service"], "ReadPropertyMultiple")
        self.assertIn("ack #7", decoded["info"])


class MstpNodeTests(unittest.TestCase):
    def test_two_nodes_form_ring_and_exchange_bacnet(self):
        n1 = MstpMasterNode(MstpNodeConfig(ts=10, max_master=30, npoll=5), VirtualDevice(1010, "Node10"))
        n2 = MstpMasterNode(MstpNodeConfig(ts=20, max_master=30, npoll=5), VirtualDevice(1020, "Node20"))
        wire: deque[tuple[int, bytes]] = deque()
        t = 0
        # Let n1 claim token after silence, discover n2, and n2 poll around to discover n1
        for _ in range(300):
            t += 10_000_000  # 10 ms step
            for tx in n1.tick(t):
                wire.append((1, tx))
            for tx in n2.tick(t):
                wire.append((2, tx))
            while wire:
                sender, raw = wire.popleft()
                f = decode_frame(raw, t)
                if sender == 1:
                    for tx in n2.on_frame(f, t):
                        wire.append((2, tx))
                else:
                    for tx in n1.on_frame(f, t):
                        wire.append((1, tx))
            if n1.ns == 20 and n2.ns == 10:
                break

        self.assertEqual((n1.ns, n2.ns), (20, 10))

        # Now n1 sends Who-Is, ReadProperty, and WriteProperty to n2
        n1.send_who_is()
        n1.send_read_property(20, OBJ_ANALOG_INPUT, 1, PROP_PRESENT_VALUE)
        n1.send_write_property(20, OBJ_ANALOG_VALUE, 1, PROP_PRESENT_VALUE, 66.0)

        for _ in range(80):
            t += 5_000_000
            for tx in n1.tick(t):
                wire.append((1, tx))
            for tx in n2.tick(t):
                wire.append((2, tx))
            while wire:
                sender, raw = wire.popleft()
                f = decode_frame(raw, t)
                if sender == 1:
                    for tx in n2.on_frame(f, t):
                        wire.append((2, tx))
                else:
                    for tx in n1.on_frame(f, t):
                        wire.append((1, tx))
            if len(n1.responses) >= 2 and 20 in n1.discovered_devices:
                break

        self.assertIn(20, n1.discovered_devices)
        self.assertEqual(n1.discovered_devices[20]["instance"], 1020)
        self.assertEqual(len(n1.responses), 2)
        self.assertAlmostEqual(n1.responses[0]["value"], 72.5, places=3)
        self.assertTrue(n1.responses[1]["ok"])
        self.assertAlmostEqual(n2.device.points[(OBJ_ANALOG_VALUE, 1)].value, 66.0)

    def test_reply_postponed_mode(self):
        n2 = MstpMasterNode(MstpNodeConfig(ts=20, reply_mode="postponed"), VirtualDevice(1020, "Node20"))
        req = decode_frame(build_frame(DATA_EXPECTING_REPLY, 20, 10, build_read_property(3, OBJ_ANALOG_INPUT, 1)))
        tx1 = n2.on_frame(req, 1_000_000)
        self.assertEqual(len(tx1), 1)
        self.assertEqual(decode_frame(tx1[0]).frame_type, REPLY_POSTPONED)
        # On next token turn, n2 emits the real ComplexAck
        tx2 = n2.on_frame(decode_frame(build_frame(TOKEN, 20, 10)), 2_000_000)
        self.assertTrue(any(decode_frame(b).frame_type == DATA_NOT_EXPECTING_REPLY for b in tx2))

    def test_two_nodes_that_claim_the_token_together_back_off(self):
        nodes = [MstpMasterNode(MstpNodeConfig(ts=ts, max_master=5, npoll=1), VirtualDevice(1000 + ts, f"N{ts}")) for ts in (1, 2)]
        polls = [n.tick(600_000_000) for n in nodes]  # a late clock: both have waited long enough
        self.assertEqual([decode_frame(p[0]).frame_type for p in polls], [POLL_FOR_MASTER] * 2)
        for node, heard in zip(nodes, reversed(polls)):
            self.assertEqual(node.on_frame(decode_frame(heard[0]), 600_000_000), [])
            self.assertEqual(node.state, "IDLE")
        # Now node 1's time is up first, and node 2 answers its poll
        poll = nodes[0].tick(1_115_000_000)
        self.assertEqual(nodes[1].tick(1_115_000_000), [])
        reply = nodes[1].on_frame(decode_frame(poll[0]), 1_115_000_000)
        nodes[0].on_frame(decode_frame(reply[0]), 1_115_000_000)
        self.assertEqual((nodes[0].ns, nodes[0].sole_master), (2, False))

    def test_a_slow_virtual_bus_still_forms_a_ring(self):
        ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=1, max_master=5, npoll=1), VirtualDevice(1001, "N1")))
        peer = MstpMasterNode(MstpNodeConfig(ts=2, max_master=5, npoll=1), VirtualDevice(1002, "N2"))
        session = LiveSession("vbus", 38400, device=ctrl)
        ctrl.send_who_is()
        session.start(virtual_bus_source(ctrl, peers=[peer], tick_s=0.06))  # both nodes are always due in the same turn
        try:
            end = time.monotonic() + 15
            while 2 not in ctrl.node.discovered_devices and time.monotonic() < end:
                time.sleep(0.05)
            self.assertIn(2, ctrl.node.discovered_devices)
        finally:
            session.stop()

    def test_pass_token_retry_and_recovery(self):
        n1 = MstpMasterNode(MstpNodeConfig(ts=10, max_master=30), VirtualDevice(1010, "Node10"))
        n1.ns = 20
        n1.sole_master = False
        n1._enter("PASS_TOKEN", 0)
        tx_retry = n1.tick(50_000_000)
        self.assertEqual(len(tx_retry), 1)
        self.assertEqual(decode_frame(tx_retry[0]).frame_type, TOKEN)
        # Second timeout triggers POLL_FOR_MASTER to find next master
        tx_pfm = n1.tick(100_000_000)
        self.assertEqual(len(tx_pfm), 1)
        self.assertEqual(decode_frame(tx_pfm[0]).frame_type, POLL_FOR_MASTER)


class VirtualBusWebAndCliTests(unittest.TestCase):
    def test_web_api_device_interaction_and_live_analysis(self):
        dev = VirtualDevice(instance=9120, name="Laptop-Web")
        ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=120, max_master=127), dev))
        session = LiveSession("virtual-bus", 38400, device=ctrl)
        srv = make_server(session, "127.0.0.1", 0)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        session.start(virtual_bus_source(ctrl))
        try:
            # Wait briefly for virtual bus frames
            time.sleep(0.25)

            def get_json(path):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
                    return json.loads(r.read())

            def post_json(path, body):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json", "X-BACnet-Token": srv.workbench_mgr.token},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read())

            st = get_json("/api/state")
            self.assertIn("device", st)
            self.assertEqual(st["device"]["ts"], 120)

            up = post_json("/api/device/point", {"obj_type": "analog-value", "instance": 1, "value": 71.0})
            self.assertTrue(up["ok"])
            self.assertAlmostEqual(up["point"]["value"], 71.0)

            self.assertTrue(post_json("/api/device/whois", {})["ok"])
            self.assertTrue(post_json("/api/device/read", {"dst": 10, "obj_type": "analog-input", "instance": 1})["ok"])
            self.assertTrue(post_json("/api/device/write", {"dst": 10, "obj_type": "analog-value", "instance": 1, "value": 73.5})["ok"])

            # Wait for virtual bus to exchange frames
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and session.snapshot()["frames"] == 0:
                time.sleep(0.05)
            an = get_json("/api/analyze")
            self.assertIn("summary", an)
            self.assertGreater(an["summary"]["frames"], 0)
        finally:
            srv.shutdown()
            srv.server_close()
            session.stop()

    def test_cli_device_headless_virtual_bus(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["mstp", "device", "--sim-peers", "--headless", "--duration", "0.25", "--mac", "30"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
