"""Tests for v0.4: MS/TP extended frames, batched walks, routed replies, SLL2 captures, BBMD renewal."""

import functools
import socket
import struct
import threading
import time
import unittest
from unittest import mock

from bacnet_tools import bacnet
from bacnet_tools import device as dv
from bacnet_tools.bip import client, live
from bacnet_tools.bip.bvlc import (
    DISTRIBUTE_BROADCAST_TO_NETWORK,
    REGISTER_FOREIGN_DEVICE,
    decode_bvlc,
    encode_broadcast_npdu,
    encode_bvlc_result,
    encode_forwarded_npdu,
)
from bacnet_tools.bip.foreign import ForeignDeviceRegistration, parse_bbmd
from bacnet_tools.decode import decode
from bacnet_tools.mstp import frames as fr
from bacnet_tools.mstp.analysis import analyze
from bacnet_tools.mstp.cobs import cobs_decode, cobs_encode
from bacnet_tools.mstp.framer import StreamFramer
from bacnet_tools.mstp.live import DeviceController
from bacnet_tools.mstp.monitor import TrafficLog
from bacnet_tools.mstp.mstp_node import MstpMasterNode, MstpNodeConfig
from bacnet_tools.pcapio import parse_capture_bytes
from tests.test_safety_fixes import DeviceCase, reply

AV = dv.OBJ_ANALOG_VALUE
RPM = dv.SVC_READ_PROPERTY_MULTIPLE
BIG_NPDU = b"\x01\x04\x02\x75\x01\x0e" + bytes(range(256)) * 4


def big_device(count, instance=77, max_apdu=480):
    points = {(AV, i): dv.BacnetPoint(AV, i, f"Zone_{i:03d}_Temperature", 20.0 + i, units=62) for i in range(1, count + 1)}
    return dv.VirtualDevice(instance=instance, points=points, max_apdu=max_apdu)


class ExtendedFrameTests(unittest.TestCase):
    def test_rfc8163_appendix_d_frame(self):
        data = bytes.fromhex("78d6003a3f000000000000000100018000783f2ee50002e4dbe8553ba00400")
        data += bytes(range(8, 256)) + bytes(range(254))
        raw = fr.build_frame(fr.IPV6_ENCAPSULATION, 1, 2, data)
        self.assertEqual(len(raw), 547)
        self.assertEqual(raw[:36].hex(), "55ff22010202191c562d83566f6a5454545454545754565"
                                         "4d5502d6a7bb05c57b18ebd00")
        self.assertEqual(raw[-7:].hex(), "a9a850cb270cb7")
        self.assertEqual(fr.decode_frame(raw).data, data)

    def test_cobs_round_trip(self):
        for data in (b"\0", b"\x55", b"\0\0", b"a\0", bytes(1500), b"x" * 253, b"x" * 254, b"x" * 255, b"x" * 254 + b"\0",
                     b"x" * 508, bytes(range(256)) * 5):
            enc = cobs_encode(data)
            self.assertNotIn(0x55, enc)
            self.assertEqual(cobs_decode(enc), data)
        self.assertIsNone(cobs_decode(b"\x55"))  # a zero code octet is never valid
        self.assertIsNone(cobs_decode(bytes([5 ^ 0x55, 1])))  # runs past the end

    def test_stream_decodes_and_counts_no_error(self):
        raw = fr.build_frame(fr.EXTENDED_DATA_EXPECTING_REPLY, 5, 9, BIG_NPDU)
        framer = StreamFramer()
        out = [f for i, b in enumerate(raw) for f in framer.feed(i, bytes([b]))]
        self.assertEqual([(f.ok, f.data, f.wire_bytes) for f in out], [(True, BIG_NPDU, len(raw))])
        self.assertEqual((framer.stats.header_crc_errors, framer.stats.noise_bytes), (0, 0))
        entry = decode(out[0])
        self.assertEqual((entry["type"], entry["service"]), ("ExtendedDataExpectingReply", "ReadPropertyMultiple"))
        log = TrafficLog()
        log.add(out[0])
        self.assertEqual((log.crc_errors, log.nodes[9]["data_frames"]), (0, 1))
        self.assertEqual(analyze(out)["summary"]["crc_error_pct"], 0)

    def test_damage_is_reported_and_next_frame_survives(self):
        raw = fr.build_frame(fr.EXTENDED_DATA_EXPECTING_REPLY, 5, 9, BIG_NPDU)
        token = fr.build_frame(fr.TOKEN, 1, 2)
        bad_crc = fr.build_frame(fr.EXTENDED_DATA_EXPECTING_REPLY, 5, 9, BIG_NPDU, corrupt_data=True)
        for damaged in (raw[:300], bad_crc):
            out = StreamFramer().feed(0, damaged + token)
            self.assertEqual([(f.frame_type, f.ok) for f in out], [(32, False), (0, True)])
            self.assertEqual(out[0].wire_bytes, len(damaged))
        self.assertFalse(fr.decode_frame(raw[:300]).data_crc_ok)

    def test_slow_long_frame_is_not_abandoned(self):
        raw = fr.build_frame(fr.EXTENDED_DATA_NOT_EXPECTING_REPLY, 5, 9, BIG_NPDU)
        framer, out, now = StreamFramer(), [], 0
        for i in range(0, len(raw), 64):  # 64 octets every 67 ms is 9600 baud, with gaps in between
            now += 67_000_000
            out += framer.feed(now, raw[i : i + 64]) + framer.flush(now + 40_000_000)
        self.assertEqual([f.ok for f in out], [True])
        framer.feed(now, raw[:100])
        framer.flush(now + 200_000_000)
        self.assertEqual(framer.stats.aborted_frames, 1)

    def test_size_limits(self):
        with self.assertRaises(ValueError):
            fr.build_frame(fr.DATA_EXPECTING_REPLY, 1, 2, bytes(502))
        with self.assertRaises(ValueError):
            fr.build_frame(fr.EXTENDED_DATA_EXPECTING_REPLY, 1, 2, bytes(1501))

    def test_node_waits_for_a_reply_still_arriving(self):
        node = MstpMasterNode(MstpNodeConfig(ts=5), dv.VirtualDevice())
        node.send_read_property(9, AV, 1)
        node.on_frame(fr.decode_frame(fr.build_frame(fr.TOKEN, 5, 9)), 0)
        self.assertEqual(node.state, "WAIT_FOR_REPLY")
        for ms in range(100, 1000, 100):
            node.note_activity(ms * 1_000_000)
            self.assertEqual(node.tick(ms * 1_000_000 + 50_000_000), [])
        self.assertTrue(node.tick(2_000_000_000))  # silence: give up and use the token


class BusController(DeviceController):
    """Controller wired straight to one peer: hands itself the token whenever a response is awaited."""

    def __init__(self, peer):
        super().__init__(MstpMasterNode(MstpNodeConfig(ts=5), dv.VirtualDevice(instance=5)))
        self.peer = peer
        self.seen = []

    def wait_response(self, invoke_id, timeout=3.0, src=None):
        self.node.state = "IDLE"
        for raw in self.node.on_frame(fr.decode_frame(fr.build_frame(fr.TOKEN, 5, 9)), 0):
            request = fr.decode_frame(raw)
            for answer in self.peer.on_frame(request, 0):
                frame = fr.decode_frame(answer)
                self.seen += [request.frame_type, frame.frame_type]
                self.on_frame(frame, 0)
        return super().wait_response(invoke_id, 0.01, src)


class BatchedWalkTests(DeviceCase):
    def walk(self, device, hook=None, timeout=1.0):
        self.requests = []

        def count(apdu, addr, sock):
            self.requests.append(apdu.service)
            return bool(hook and hook(apdu, addr, sock))

        d = self.fake(device, count)
        return client.walk_device("127.0.0.1", device_instance=77, target_port=d.port, timeout=timeout)

    def assert_whole(self, res, count):
        self.assertTrue(res["complete"], res["warnings"])
        self.assertEqual([(o["instance"], o["name"], o["present_value"]) for o in res["objects"]],
                         [(i, f"Zone_{i:03d}_Temperature", 20.0 + i) for i in range(1, count + 1)])

    def test_300_points_take_few_requests(self):
        for max_apdu, most in ((480, 60), (1476, 25)):
            with self.subTest(max_apdu=max_apdu):
                res = self.walk(big_device(300, max_apdu=max_apdu))
                self.assert_whole(res, 300)
                self.assertEqual((res["name"], res["objects"][0]["unit_name"]), ("BACnet-Laptop", "degC"))
                self.assertLessEqual(len(self.requests), most)

    def test_device_without_rpm(self):
        def hook(apdu, addr, sock):
            if apdu.service == RPM:
                reply(sock, addr, bytes([0x60, apdu.invoke_id, 9]))
                return True

        self.assert_whole(self.walk(big_device(40), hook), 40)
        self.assertEqual(self.requests.count(RPM), 1)
        self.assertLess(len(self.requests), 90)  # the object list itself is read whole

    def test_batches_shrink_when_the_reply_is_too_big(self):
        def hook(apdu, addr, sock):
            if apdu.service == RPM and len(apdu.body) > 60:
                reply(sock, addr, bytes([0x71, apdu.invoke_id, 4]))
                return True

        self.assert_whole(self.walk(big_device(40), hook), 40)
        self.assertLess(len(self.requests), 40)

    def test_device_that_drops_big_requests(self):
        res = self.walk(big_device(20), lambda a, *_: a.service == RPM and len(a.body) > 60, timeout=0.05)
        self.assert_whole(res, 20)

    def test_one_refused_object_does_not_spoil_the_rest(self):
        bad = dv.encode_ctx_object_id(0, AV, 7)

        def hook(apdu, addr, sock):
            if apdu.service == RPM and bad in apdu.body:
                reply(sock, addr, bytes([0x50, apdu.invoke_id, RPM, 0x91, 1, 0x91, 31]))
                return True

        self.assert_whole(self.walk(big_device(40), hook), 40)
        self.assertLess(len(self.requests), 40)

    def test_device_that_goes_silent_is_not_waited_for_object_by_object(self):
        res = self.walk(big_device(60), lambda *_: len(self.requests) > 4, timeout=0.05)
        self.assertFalse(res["complete"])
        self.assertEqual(len(res["objects"]), 60)
        self.assertLess(len(self.requests), 40)

    def test_mstp_walk_uses_batches_and_extended_frames(self):
        peer = MstpMasterNode(MstpNodeConfig(ts=9), big_device(100, max_apdu=1476))
        ctrl = BusController(peer)
        res = ctrl.walk_peer(9, device_instance=77)
        self.assert_whole(res, 100)
        self.assertEqual(res["mac"], 9)
        self.assertIn(fr.EXTENDED_DATA_NOT_EXPECTING_REPLY, ctrl.seen)
        self.assertLess(len(ctrl.seen) // 2, 15)

    def test_rpm_reports_array_index(self):
        npdu = dv.build_read_property_multiple(1, [(8, 77, [(76, 0), (76, 2), 77])])
        _, ack = big_device(3).handle_npdu(npdu)
        props = dv.decode_rpm_ack(bacnet.parse_apdu(bacnet.parse_npdu(ack).payload))[0]["properties"]
        self.assertEqual([(p.get("array_index"), p["value"]) for p in props], [(0, 4), (2, (AV, 1)), (None, "BACnet-Laptop")])


class VirtualDeviceReplyTests(unittest.TestCase):
    def ask(self, npdu):
        res = dv.VirtualDevice(instance=77).handle_npdu(npdu)
        return res and bacnet.parse_npdu(res[1])

    def request(self, **route):
        apdu = bacnet.parse_npdu(dv.build_read_property(3, 8, 77, 77)).payload
        return bacnet.build_npdu(apdu, expecting_reply=True, **route)

    def test_reply_returns_through_the_router(self):
        out = self.ask(self.request(snet=2001, sadr=b"\x0c"))
        self.assertEqual((out.dnet, out.dadr, bacnet.parse_apdu(out.payload).invoke_id), (2001, b"\x0c", 3))
        self.assertIsNone(self.ask(self.request()).dnet)

    def test_requests_for_other_networks_are_ignored(self):
        self.assertIsNone(self.ask(self.request(dnet=9, dadr=b"\x01")))
        self.assertIsNotNone(self.ask(dv.build_who_is()))

    def test_reply_larger_than_the_client_accepts_is_aborted(self):
        npdu = bytearray(dv.build_read_property_multiple(3, [(8, 77, [77, 121, 70])]))
        npdu[3] = 0x00  # client accepts 50 octets
        out = bacnet.parse_apdu(self.ask(bytes(npdu)).payload)
        self.assertEqual((out.pdu_type, out.invoke_id, out.body), (bacnet.PDU_ABORT, 3, b"\x04"))


class Sll2Tests(unittest.TestCase):
    def test_any_interface_capture(self):
        bip = encode_broadcast_npdu(dv.build_who_is())
        udp = struct.pack(">HHHH", 47808, 47808, 8 + len(bip), 0) + bip
        ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, b"\x0a\0\0\x01", b"\x0a\0\0\xff") + udp
        recs = [struct.pack(">HHIHBB8s", proto, 0, 2, 1, 1, 6, b"\x02\0\0\0\0\x01") + ip for proto in (0x0800, 0x86DD)]
        recs.append(b"\x08\x00")  # truncated
        data = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 276)
        for r in recs:
            data += struct.pack("<IIII", 1, 0, len(r), len(r)) + r
        cap = parse_capture_bytes(data)
        self.assertEqual((cap.protocol, [p.src_ip for p in cap.packets], cap.non_bacnet_packets), ("bacnet-ip", ["10.0.0.1"], 2))


class ForeignRegistrationTests(DeviceCase):
    BBMD = ("10.0.0.2", 47808)

    def result(self, reg, code, now, src="10.0.0.2"):
        reg.on_packet(decode_bvlc(encode_bvlc_result(code), src_ip=src, src_port=47808), now)

    def test_parse(self):
        self.assertEqual(parse_bbmd("10.0.0.2"), self.BBMD)
        self.assertEqual(parse_bbmd(" 10.0.0.2:47809 "), ("10.0.0.2", 47809))
        self.assertIsNone(parse_bbmd(""))
        self.assertIsNone(parse_bbmd(None))

    def test_renews_before_expiry_and_retries(self):
        reg = ForeignDeviceRegistration(self.BBMD, ttl_s=60, retry_s=5)
        self.assertEqual(decode_bvlc(reg.poll(0)).bvlc_detail["ttl"], 60)
        self.assertIsNone(reg.poll(1))
        self.result(reg, 0, 1, src="10.0.0.9")  # not our BBMD
        self.assertEqual(reg.state, "registering")
        self.result(reg, 0, 1)
        self.assertEqual((reg.state, reg.poll(30)), ("registered", None))
        self.assertTrue(reg.poll(31))
        for now in (36, 41, 46, 51, 56):  # unanswered, but still within the time-to-live
            self.assertTrue(reg.poll(now))
            self.assertIsNone(reg.problem)
        self.assertTrue(reg.poll(61))
        self.assertIn("not answering", reg.problem)
        self.result(reg, 0, 62)
        self.assertIsNone(reg.problem)

    def test_refusal_and_forgotten_registration(self):
        reg = ForeignDeviceRegistration(self.BBMD)
        reg.poll(0)
        self.result(reg, 0x0030, 1)
        self.assertIn("refused", reg.problem)
        self.assertIsNone(reg.poll(2))
        self.assertTrue(reg.poll(31))  # keeps trying, slowly
        self.result(reg, 0, 32)
        self.result(reg, 0x0060, 33)
        self.assertTrue(reg.poll(33))

    def bbmd(self, code=0):
        """A BBMD on loopback that answers registrations and forwards one I-Am per Who-Is."""
        self.registrations = 0
        d = self.fake()
        real = client.decode_bvlc
        device = dv.VirtualDevice(instance=4242)

        def run():
            while not d._stop.is_set():
                try:
                    data, addr = d.sock.recvfrom(2048)
                except OSError:
                    continue
                pkt = real(data)
                if pkt.bvlc_function == REGISTER_FOREIGN_DEVICE:
                    self.registrations += 1
                    if code is not None:
                        d.sock.sendto(encode_bvlc_result(code), addr)
                elif pkt.bvlc_function == DISTRIBUTE_BROADCAST_TO_NETWORK:
                    d.sock.sendto(encode_forwarded_npdu("10.9.9.9", 47808, device.handle_npdu(pkt.npdu)[1]), addr)

        d._stop.set()
        d._thread.join()
        d._stop.clear()
        d._thread = threading.Thread(target=run, daemon=True)
        d._thread.start()
        return ("127.0.0.1", d.port)

    def discover(self, bbmd):
        return client.discover(bind_ip="127.0.0.1", port=0, timeout=0.3, bbmd=bbmd)

    def test_discover_through_bbmd(self):
        self.assertEqual([(d["ip"], d["instance"]) for d in self.discover(self.bbmd())], [("10.9.9.9", 4242)])

    def test_discover_reports_refusal(self):
        with self.assertRaisesRegex(ValueError, "refused foreign-device registration"):
            self.discover(self.bbmd(0x0030))

    def test_discover_reports_an_unreachable_bbmd(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with self.assertRaisesRegex(TimeoutError, "did not confirm foreign-device registration"):
            self.discover(("127.0.0.1", port))

    def listen(self, bbmd, until):
        sess = live.BipLiveSession("udp")
        fast = functools.partial(ForeignDeviceRegistration, ttl_s=1, retry_s=0.2)
        with mock.patch.object(live, "ForeignDeviceRegistration", fast):
            sess.start(live.udp_source("127.0.0.1", 0, bbmd))
            deadline = time.monotonic() + 5
            while not until(sess) and time.monotonic() < deadline:
                time.sleep(0.02)
            sess.stop()
        return sess

    def test_listener_keeps_renewing(self):
        sess = self.listen(self.bbmd(), lambda _s: self.registrations >= 3)
        self.assertGreaterEqual(self.registrations, 3)
        self.assertIsNone(sess.error)

    def test_listener_shows_problems(self):
        self.assertIn("refused", self.listen(self.bbmd(0x0030), lambda s: s.error).error)
        self.assertIn("not answering", self.listen(self.bbmd(None), lambda s: s.error).error)


if __name__ == "__main__":
    unittest.main()
