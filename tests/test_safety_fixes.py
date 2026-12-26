"""Regression tests for v0.3.1: override ledger, web request guard, and client data integrity."""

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

from bacnet_tools import bacnet, decode, release_timer
from bacnet_tools import device as dv
from bacnet_tools.bip import client
from bacnet_tools.bip.bvlc import decode_bvlc, encode_unicast_npdu
from bacnet_tools.ledger import OverrideLedger, applied_writes, timed_slots
from bacnet_tools.ledger_store import PersistentOverrideLedger
from bacnet_tools.mstp.live import DeviceController, LiveSession
from bacnet_tools.mstp.mstp_node import MstpMasterNode, MstpNodeConfig
from bacnet_tools.shell import BACnetShell
from bacnet_tools.snapshot import snapshot_warnings
from bacnet_tools.web import WorkbenchManager, _host_allowed, make_server

AV = dv.OBJ_ANALOG_VALUE


class FakeDevice:
    """UDP device on loopback. `hook(apdu, addr, sock)` returns True when it handled the request."""

    def __init__(self, device=None, hook=None):
        self.device = device or dv.VirtualDevice(instance=77)
        self.hook = hook
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except OSError:
                continue
            npdu = decode_bvlc(data).npdu
            apdu = bacnet.parse_apdu(bacnet.parse_npdu(npdu).payload)
            if self.hook and self.hook(apdu, addr, self.sock):
                continue
            res = self.device.handle_npdu(npdu)
            if res is not None:
                self.sock.sendto(encode_unicast_npdu(res[1]), addr)

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


class DeviceCase(unittest.TestCase):
    def fake(self, device=None, hook=None):
        d = FakeDevice(device, hook)
        self.addCleanup(d.close)
        return d


def reply(sock, addr, apdu: bytes):
    sock.sendto(encode_unicast_npdu(b"\x01\x00" + apdu), addr)


class SegmentedServer:
    """Minimal ASHRAE 135 segment sender: honours ACKs and NAKs, and can lose segments once or always."""

    def __init__(self, service, chunks, window=2, lose_once=(), lose_always=()):
        self.service, self.chunks, self.window = service, chunks, window
        self.lose_once, self.lose_always = set(lose_once), set(lose_always)

    def _send(self, sock, addr, invoke_id, first, count):
        for i in range(first, min(first + count, len(self.chunks))):
            if i in self.lose_always:
                continue
            if i in self.lose_once:
                self.lose_once.discard(i)
                continue
            more = 0x04 if i < len(self.chunks) - 1 else 0
            reply(sock, addr, bytes([0x38 | more, invoke_id, i & 0xFF, self.window, self.service]) + self.chunks[i])

    def __call__(self, apdu, addr, sock):
        if apdu.pdu_type == bacnet.PDU_CONFIRMED:
            self._send(sock, addr, apdu.invoke_id, 0, 1)
        elif apdu.pdu_type == bacnet.PDU_SEGMENT_ACK:
            self._send(sock, addr, apdu.invoke_id, apdu.seq_num + 1, self.window)
        return True


def object_list_chunks(count=30, per_segment=5):
    head = dv.encode_ctx_object_id(0, 8, 77) + dv.encode_ctx_unsigned(1, 76) + dv.encode_ctx_open(3)
    ids = [dv.encode_app_object_id(0, i) for i in range(count)]
    chunks = [b"".join(ids[i:i + per_segment]) for i in range(0, count, per_segment)]
    chunks[0] = head + chunks[0]
    chunks[-1] += dv.encode_ctx_close(3)
    return chunks


class SegmentationTests(DeviceCase):
    def read_list(self, server):
        d = self.fake(hook=server)
        return client.read_property("127.0.0.1", 8, 77, 76, target_port=d.port, timeout=0.4)

    def test_complete_reply_is_reassembled(self):
        res = self.read_list(SegmentedServer(12, object_list_chunks()))
        self.assertEqual([v[1] for v in res["value"]], list(range(30)))

    def test_lost_segment_is_resent_not_skipped(self):
        for lost in (1, 2, 3, 5):
            with self.subTest(lost=lost):
                res = self.read_list(SegmentedServer(12, object_list_chunks(), lose_once={lost}))
                self.assertEqual([v[1] for v in res["value"]], list(range(30)))

    def test_segment_that_never_arrives_is_an_error(self):
        with self.assertRaisesRegex(TimeoutError, "incomplete segmented response"):
            self.read_list(SegmentedServer(12, object_list_chunks(), lose_always={2}))

    def test_sequence_numbers_wrap_past_255(self):
        asm = bacnet.SegmentReassembler()
        whole = None
        for i in range(300):
            _, whole = asm.add(bacnet.Apdu(3, 12, 1, True, bytes([i & 0xFF]), i < 299, i & 0xFF, 16))
        self.assertEqual(whole.body, bytes(i & 0xFF for i in range(300)))

    def test_reassembler_naks_gap_once_and_ignores_duplicates(self):
        asm = bacnet.SegmentReassembler()

        def seg(i):
            return bacnet.Apdu(3, 12, 1, True, bytes([i]), True, i, 4)

        self.assertEqual(asm.add(seg(0))[0], (0, False))
        self.assertEqual(asm.add(seg(2))[0], (0, True))
        self.assertIsNone(asm.add(seg(3))[0])
        self.assertIsNone(asm.add(seg(1))[0])
        self.assertIsNone(asm.add(seg(0))[0])  # stale duplicate
        self.assertEqual(asm.chunks, [b"\x00", b"\x01"])

    def test_segmented_read_range_and_alarms(self):
        body = (
            dv.encode_ctx_object_id(0, 20, 1) + dv.encode_ctx_unsigned(1, 131) + dv.encode_ctx_bytes(3, b"\x05\xc0")
            + dv.encode_ctx_unsigned(4, 2) + dv.encode_ctx_open(5)
            + dv.encode_app_real(70.5) + dv.encode_app_real(71.5) + dv.encode_ctx_close(5)
        )
        d = self.fake(hook=SegmentedServer(26, [body[:9], body[9:20], body[20:]]))
        res = client.read_range("127.0.0.1", 20, 1, target_port=d.port, timeout=0.5)
        self.assertEqual((res["ok"], res["item_count"], res["items"]), (True, 2, [70.5, 71.5]))

        alarm = dv.encode_app_object_id(0, 5) + dv.encode_app_enum(3) + dv.encode_app_bitstring((True, True, True))
        d = self.fake(hook=SegmentedServer(3, [alarm, alarm]))
        res = client.get_alarms("127.0.0.1", use_summary=True, target_port=d.port, timeout=0.5)
        self.assertEqual(len(res["alarms"]), 2)

    def test_single_segment_is_never_reported_as_a_whole_answer(self):
        res = dv.decode_client_response(bacnet.Apdu(3, 12, 1, True, b"", True, 0, 4), 5)
        self.assertFalse(res["ok"])


class ResponseMatchingTests(DeviceCase):
    def test_ack_from_another_address_is_ignored(self):
        other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        other.bind(("127.0.0.1", 0))
        self.addCleanup(other.close)

        def hook(apdu, addr, _sock):
            reply(other, addr, bytes([0x20, apdu.invoke_id, 15]))
            return True

        d = self.fake(hook=hook)
        with self.assertRaises(TimeoutError):
            client.write_property("127.0.0.1", AV, 1, 5, target_port=d.port, timeout=0.2)

    def test_reply_for_another_service_is_ignored(self):
        def hook(apdu, addr, sock):
            reply(sock, addr, bytes([0x20, apdu.invoke_id, 5]))
            return False  # then answer properly

        d = self.fake(hook=hook)
        res = client.read_property("127.0.0.1", AV, 1, target_port=d.port, timeout=0.5)
        self.assertEqual(res["value"], 70.0)

    def test_hostname_targets_still_work(self):
        d = self.fake()
        self.assertTrue(client.read_property("localhost", AV, 1, target_port=d.port, timeout=1)["ok"])

    def test_mstp_reply_must_come_from_the_addressed_mac(self):
        ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=1), dv.VirtualDevice(instance=1)))
        ctrl.node.responses.append({"invoke_id": 9, "src": 4, "ok": True})
        with self.assertRaises(TimeoutError):
            ctrl.wait_response(9, timeout=0.05, src=5)
        self.assertTrue(ctrl.wait_response(9, timeout=0.05, src=4)["ok"])


class CovTests(DeviceCase):
    def test_refused_subscription_raises(self):
        d = self.fake()  # VirtualDevice answers SubscribeCOV with an Error
        with self.assertRaisesRegex(ValueError, "refused SubscribeCOV"):
            client.stream_cov("127.0.0.1", AV, 1, target_port=d.port, duration_s=0.2, timeout=0.5)

    def test_accepted_subscription_with_no_changes_is_quiet(self):
        d = self.fake(hook=lambda a, addr, s: reply(s, addr, bytes([0x20, a.invoke_id, 5])) or True)
        self.assertEqual(client.stream_cov("127.0.0.1", AV, 1, target_port=d.port, duration_s=0.2, timeout=0.5), [])


    def _renewal(self, answer):
        """Accept the first subscription, then let `answer` handle renewals, with the clock running 20x."""
        seen = []

        def hook(apdu, addr, sock):
            seen.append(apdu.invoke_id)
            if len(seen) == 1:
                reply(sock, addr, bytes([0x20, apdu.invoke_id, 5]))
            else:
                answer(apdu, addr, sock)
            return True

        d = self.fake(hook=hook)
        real = time.monotonic
        with mock.patch.object(client.time, "monotonic", lambda: real() * 20):
            client.stream_cov("127.0.0.1", AV, 1, target_port=d.port, duration_s=60, lifetime_s=10, timeout=5)

    def test_refused_renewal_raises(self):
        with self.assertRaisesRegex(ValueError, "refused SubscribeCOV renewal"):
            self._renewal(lambda a, addr, s: reply(s, addr, bytes([0x50, a.invoke_id, 5, 0x91, 5, 0x91, 29])))

    def test_unanswered_renewals_raise(self):
        with self.assertRaisesRegex(TimeoutError, "stopped answering"):
            self._renewal(lambda *_a: None)

    def test_accepted_renewals_keep_streaming(self):
        self._renewal(lambda a, addr, s: reply(s, addr, bytes([0x20, a.invoke_id, 5])))


class WalkTests(DeviceCase):
    @staticmethod
    def _index(apdu):
        return apdu.body[-1] if apdu.service == 12 and apdu.body[-2:-1] == b"\x29" else None

    @staticmethod
    def _no_batches(apdu, addr, sock):
        """Refuse ReadPropertyMultiple and whole-list reads, so entries are read one at a time."""
        if apdu.service == 14 or (apdu.service == 12 and apdu.body[-2:] == b"\x19\x4c"):
            reply(sock, addr, bytes([0x60, apdu.invoke_id, 9]))
            return True
        return False

    def test_full_walk_reports_complete(self):
        d = self.fake()
        res = client.walk_device("127.0.0.1", target_port=d.port, timeout=0.5)
        self.assertEqual((res["complete"], res["warnings"], len(res["objects"])), (True, [], 8))

    def test_unreadable_entry_is_reported(self):
        d = self.fake(hook=lambda a, addr, s: self._no_batches(a, addr, s) or self._index(a) == 3)
        res = client.walk_device("127.0.0.1", target_port=d.port, timeout=0.05)
        self.assertFalse(res["complete"])
        self.assertEqual((res["missing_indexes"], len(res["objects"])), ([3], 7))
        self.assertIn("1 of 9", res["warnings"][0])

    def test_second_pass_recovers_a_flaky_entry(self):
        drops = [0]

        def hook(a, addr, s):
            if self._no_batches(a, addr, s):
                return True
            if self._index(a) == 3 and drops[0] < 2:  # first try and its retry
                drops[0] += 1
                return True
            return False

        d = self.fake(hook=hook)
        res = client.walk_device("127.0.0.1", target_port=d.port, timeout=0.05)
        self.assertTrue(res["complete"], res["warnings"])
        self.assertEqual(len(res["objects"]), 8)

    def test_collect_object_list_gives_up_on_a_dead_device(self):
        calls = []

        def read(i):
            calls.append(i)
            return {"ok": True, "value": 500} if i == 0 else {"ok": False, "error": "timeout"}

        ids, expected, missing = dv.collect_object_list(read)
        self.assertEqual((ids, expected, len(missing), len(calls)), ([], 500, 500, 4))

    def test_incomplete_snapshot_is_flagged_in_diff(self):
        good, bad = {"complete": True}, {"complete": False, "warnings": ["1 of 9 missing"]}
        self.assertEqual(snapshot_warnings(good, {}), [])  # snapshots saved by older versions
        self.assertIn("after snapshot is incomplete: 1 of 9 missing", snapshot_warnings(good, bad))


class CharacterSetTests(unittest.TestCase):
    def test_character_sets(self):
        text = "B\u00fcro"
        for raw in (
            b"\x00" + text.encode("utf-8"),
            b"\x01\x04\xe4" + text.encode("cp1252"),
            b"\x03" + text.encode("utf-32-be"),
            b"\x04" + text.encode("utf-16-be"),
            b"\x05" + text.encode("latin-1"),
        ):
            with self.subTest(charset=raw[0]):
                self.assertEqual(bacnet.decode_char_string(raw), text)
                tagged = dv._encode_tag_header(7, False, len(raw)) + raw
                self.assertEqual(dv._decode_app_value(tagged, 0)[1], text)
        self.assertEqual(bacnet.decode_char_string(b""), "")
        body = dv._encode_tag_header(7, False, 9) + b"\x04" + text.encode("utf-16-be")
        self.assertIn(text, decode._app_value(body, 0)[0])


class WebCase(DeviceCase):
    def setUp(self):
        self.dev = self.fake()
        self.point = self.dev.device.points[(AV, 1)]
        self.start(WorkbenchManager())

    def start(self, mgr):
        self.mgr = mgr
        srv = make_server(mgr, "127.0.0.1", 0)
        self.http_port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def req(self, method, path, body=None, token=True, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.http_port, timeout=10)
        try:
            if token:
                headers["X-BACnet-Token"] = self.mgr.token
            conn.request(method, path, None if body is None else json.dumps(body), headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def point_body(self, **extra):
        return {"target_ip": "127.0.0.1", "port": self.dev.port, "obj_type": "analog-value", "instance": 1, **extra}

    def active(self):
        return self.req("GET", "/api/ledger")[1]["active"]


class RequestGuardTests(WebCase):
    def refused(self, *args, **kw):
        status, _ = self.req(*args, **kw)
        self.assertEqual(status, 403)
        self.assertEqual(self.point.value, 70.0)

    def test_foreign_requests_cannot_write(self):
        body = self.point_body(value=99, priority=8)
        self.refused("POST", "/api/ip/write", body, Host="evil.example")
        self.refused("POST", "/api/ip/write", body, Origin="http://evil.example")
        self.refused("POST", "/api/ip/write", body, Origin="null")
        self.refused("POST", "/api/ip/write", body, token=False)
        self.refused("POST", "/api/ip/write", body, token=False, **{"X-BACnet-Token": "wr\u00f6ng"})
        self.refused("DELETE", "/api/profiles?name=x", token=False)

    def test_rebound_host_cannot_read_token(self):
        self.refused("GET", "/api/token", token=False, Host="evil.example")
        self.refused("GET", "/api/token", token=False, Origin="http://evil.example")

    def test_own_page_can_write(self):
        own = f"127.0.0.1:{self.http_port}"
        self.assertEqual(self.req("GET", "/api/token", token=False)[1]["token"], self.mgr.token)
        status, res = self.req("POST", "/api/ip/write", self.point_body(value=71, priority=8), Origin=f"http://{own}")
        self.assertEqual((status, res["ok"], self.point.value), (200, True, 71.0))

    def test_host_rules(self):
        for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765", "192.168.1.5", "bench-pc:80"):
            self.assertTrue(_host_allowed(host, "bench-pc"), host)
        for host in (None, "", "evil.example", "127.0.0.1.evil.example", "localhost.evil.example", "[bad"):
            self.assertFalse(_host_allowed(host, "bench-pc"), host)


class LedgerWebTests(WebCase):
    def test_write_without_priority_is_released_from_the_slot_it_used(self):
        self.req("POST", "/api/ip/write", self.point_body(value=88))
        self.assertEqual(self.active()[0]["priority"], 16)
        self.assertTrue(self.req("POST", "/api/ledger/release-all", {})[1]["ok"])
        self.assertEqual((self.point.value, self.point.active_priority(), self.active()), (70.0, None, []))

    def test_single_release_clears_every_matching_entry_only(self):
        for value, prio in ((80, 8), (81, 8), (82, 9)):
            self.req("POST", "/api/ip/write", self.point_body(value=value, priority=prio))
        self.req("POST", "/api/ip/relinquish", self.point_body(priority=8, obj_type="av"))
        self.assertEqual([(e["type_name"], e["priority"]) for e in self.active()], [("analog-value", 9)])
        self.req("POST", "/api/ip/write", self.point_body(value=0, value_type="null", priority=9))
        self.assertEqual(self.active(), [])

    def test_write_property_multiple_is_tracked(self):
        w = {"obj_type": "av", "instance": 1, "value": 77, "priority": 8}
        base = {"target_ip": "127.0.0.1", "port": self.dev.port}
        self.req("POST", "/api/ip/wpm", {**base, "writes": [w]})
        self.assertEqual([(e["new_value"], e["priority"]) for e in self.active()], [(77, 8)])
        self.req("POST", "/api/ip/wpm", {**base, "writes": [{**w, "value": None}]})
        self.assertEqual(self.active(), [])

    def test_partly_failed_multiple_write_tracks_what_was_applied(self):
        writes = [
            {"obj_type": "av", "instance": 1, "value": 77, "priority": 8},
            {"obj_type": "av", "instance": 999, "value": 1, "priority": 8},
            {"obj_type": "bv", "instance": 1, "value": 0, "priority": 8},
        ]
        _, res = self.req("POST", "/api/ip/wpm", {"target_ip": "127.0.0.1", "port": self.dev.port, "writes": writes})
        self.assertEqual((res["ok"], res["first_failed"], res["error"]), (False, [AV, 999, 85], "class=1 code=31"))
        self.assertEqual([(e["instance"], e["confirmed"]) for e in self.active()], [(1, True)])

    def test_out_of_service_is_tracked_and_restored(self):
        self.req("POST", "/api/ip/write", self.point_body(prop_id=81, value=True, value_type="bool"))
        self.assertTrue(self.point.out_of_service)
        self.assertIsNone(self.active()[0]["priority"])
        self.assertTrue(self.req("POST", "/api/ledger/release-all", {})[1]["ok"])
        self.assertFalse(self.point.out_of_service)

    def test_unanswered_write_is_unconfirmed_then_dismissable(self):
        silent = self.fake(hook=lambda *_a: True)
        status, _ = self.req("POST", "/api/ip/write", self.point_body(port=silent.port, value=5, priority=8, timeout=0.1))
        self.assertEqual(status, 400)
        entry = self.active()[0]
        self.assertFalse(entry["confirmed"])
        self.assertEqual(self.req("POST", "/api/ledger/dismiss", {"ids": [entry["id"]]})[1]["dismissed"], 1)
        self.assertEqual(self.active(), [])

    def test_earlier_session_overrides_need_explicit_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            self.start(WorkbenchManager(ledger=PersistentOverrideLedger(path)))
            self.req("POST", "/api/ip/write", self.point_body(value=88, priority=8))

            self.start(WorkbenchManager(ledger=PersistentOverrideLedger(path)))  # restart
            entry = self.active()[0]
            self.assertFalse(entry["this_session"])
            res = self.req("POST", "/api/ledger/release-all", {})[1]
            self.assertEqual((res["released"], res["not_attempted"], self.point.value), ([], [entry["id"]], 88.0))
            res = self.req("POST", "/api/ledger/release-all", {"ids": [entry["id"]]})[1]
            self.assertEqual((res["released"], self.point.value, self.active()), ([entry["id"]], 70.0, []))

    def test_mstp_release_refuses_a_different_trunk(self):
        ctrl = DeviceController(MstpMasterNode(MstpNodeConfig(ts=1), dv.VirtualDevice(instance=1)))
        ctrl.write_peer_property = lambda *_a, **_k: self.fail("must not write to the wrong trunk")
        self.mgr.session = LiveSession("device@COM4 (MAC 1)", device=ctrl)
        self.mgr.ledger.record(transport="mstp", target="5", link="device@COM3", obj_type="av", instance=1, priority=8)
        res = self.mgr.release_overrides()
        self.assertIn("COM3", res["failed"][0]["error"])
        self.assertEqual(len(self.active()), 1)


class TimedOverrideTests(WebCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: self.mgr.timer.close())

    def later(self, minutes):
        """Move the timer's clock on."""
        end = release_timer.until_iso(minutes)
        patch = mock.patch.object(release_timer, "now_iso", lambda: end)
        patch.start()
        self.addCleanup(patch.stop)

    def released(self, wait=10):
        end = time.monotonic() + wait
        while self.active() and time.monotonic() < end:
            time.sleep(0.05)
        return not self.active()

    def write(self, value=88, **kw):
        return self.req("POST", "/api/ip/write", self.point_body(value=value, priority=8, **kw))

    def test_released_when_the_time_is_up_and_not_before(self):
        self.assertTrue(self.write(minutes=30)[1]["ok"])
        self.assertTrue(1790 <= self.active()[0]["left"] <= 1800)
        time.sleep(release_timer.POLL_S * 3)
        self.assertEqual(self.point.value, 88.0)
        self.later(31)
        self.assertTrue(self.released())
        self.assertEqual((self.point.value, self.point.active_priority()), (70.0, None))

    def test_the_last_command_sets_the_time(self):
        self.write(minutes=2)
        self.write(value=89, minutes=480)
        self.assertEqual([e["left"] is None for e in self.active()], [True, False])
        self.later(5)
        time.sleep(release_timer.POLL_S * 3)
        self.assertEqual(self.point.value, 89.0)
        self.write(value=90)  # no time limit any more
        self.assertEqual({e["left"] for e in self.active()}, {None})

    def test_bad_times_are_refused_before_anything_is_written(self):
        for minutes in (0, -1, 481, "soon", "nan"):
            self.assertEqual(self.write(minutes=minutes)[0], 400, minutes)
        self.assertEqual(self.req("POST", "/api/ip/write", self.point_body(value=1, prop_id=104, minutes=2))[0], 400)
        self.assertEqual((self.point.value, self.active()), (70.0, []))

    def test_a_failed_release_is_tried_again(self):
        real, fails = self.mgr.timer.send, [ValueError("busy")]

        def send(entry):
            if fails:
                raise fails.pop()
            real(entry)

        with mock.patch.object(release_timer, "RETRY_S", 1.0), mock.patch.object(self.mgr.timer, "send", send):
            self.write(minutes=2)
            self.later(3)
            end = time.monotonic() + 5
            while not self.active()[0]["release_error"] and time.monotonic() < end:
                time.sleep(0.05)
            self.assertEqual(self.active()[0]["release_error"], "busy")
            self.assertTrue(self.released())
        self.assertEqual(self.point.value, 70.0)

    def test_another_controller_at_the_same_address_is_left_alone(self):
        inst = self.dev.device.instance
        self.write(minutes=2, device_instance=inst)
        self.dev.device.instance = inst + 1
        with self.assertRaisesRegex(ValueError, "no longer device"):
            self.mgr.timer.send(self.mgr.ledger.active()[0])
        self.assertEqual(self.point.value, 88.0)
        self.dev.device.instance = inst
        self.later(3)
        self.assertTrue(self.released())

    def test_closing_releases_timed_overrides_only(self):
        self.write(minutes=480)
        self.mgr.timer.close()
        self.assertEqual((self.point.value, self.active()), (70.0, []))
        self.write()
        self.mgr.timer.close()
        self.assertEqual((self.point.value, len(self.active())), (88.0, 1))

    def test_an_earlier_session_is_not_released_by_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            first = PersistentOverrideLedger(path)
            first.record(target="10.0.0.1", obj_type="av", instance=1, priority=8, until_iso="2020-01-01T00:00:00+00:00")
            self.assertEqual(len(timed_slots(first.active())), 1)
            self.assertEqual(timed_slots(PersistentOverrideLedger(path).active()), [])


class LedgerModelTests(unittest.TestCase):
    def test_slot_matching_normalizes_names_and_addresses(self):
        led = OverrideLedger()
        led.record(target="10.0.0.1", port=47808, dnet=5, dadr="12", obj_type="av", instance=1, priority=8)
        slot = {"target": "10.0.0.1", "port": 47808, "dnet": 5, "obj_type": 2, "instance": 1, "priority": 8}
        self.assertEqual(led.release_slot(**slot, dadr="13"), 0)
        self.assertEqual(led.release_slot(**slot, dadr="0C"), 1)

    def test_applied_writes(self):
        w = [(2, 1, 85, 1, None, 8), (5, 1, 85, 1, None, 8), (2, 1, 81, True, None, None)]
        self.assertEqual([c for _, c in applied_writes(w, {"ok": True})], [True] * 3)
        self.assertEqual([c for _, c in applied_writes(w, None)], [False] * 3)
        self.assertEqual(applied_writes(w, {"ok": False, "pdu": "Reject"}), [])
        # the wire groups writes by object, so both writes to 2,1 precede 5,1
        got = applied_writes(w, {"ok": False, "pdu": "Error", "first_failed": (5, 1, 85)})
        self.assertEqual([x for x, _ in got], [w[0], w[2]])

    def test_two_processes_share_one_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (PersistentOverrideLedger(Path(tmp) / "x" / "ledger.db") for _ in range(2))
            ea = a.record(target="10.0.0.1", obj_type="av", instance=1, priority=8, new_value=1.5)
            eb = b.record(target="10.0.0.2", obj_type="av", instance=2, priority=8, new_value="on")
            self.assertNotEqual(ea["id"], eb["id"])
            self.assertEqual([e["this_session"] for e in a.active()], [True, False])
            a.mark_released(eb["id"])
            self.assertEqual([e["id"] for e in b.active()], [ea["id"]])
            self.assertEqual(a.to_csv().count("\n"), 3)

    def test_unusable_file_keeps_tracking_in_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "ledger.db"
            bad.write_bytes(b"this is not a database, but it is long enough to look like a file" * 20)
            before = bad.read_bytes()
            led = PersistentOverrideLedger(bad)
            led.record(target="10.0.0.1", obj_type="av", instance=1, priority=8)
            self.assertEqual(len(led.active()), 1)
            self.assertIn("not being saved", led.error)
            self.assertEqual(bad.read_bytes(), before)


class ShellLedgerTests(DeviceCase):
    def run_lines(self, sh, *lines):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for line in lines:
                sh.onecmd(sh.precmd(line))
        return out.getvalue()

    def test_release_and_release_all(self):
        d = self.fake()
        pt = d.device.points[(AV, 1)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            sh = BACnetShell(ledger=PersistentOverrideLedger(path))
            sh.target_ip, sh.port = "127.0.0.1", d.port
            self.assertIn("ok", self.run_lines(sh, "set av 1 80 9"))
            self.assertEqual((pt.value, len(sh.ledger.active())), (80.0, 1))
            self.run_lines(sh, "release analog-value 1 9")
            self.assertEqual(sh.ledger.active(), [])
            self.run_lines(sh, "set av 1 80")
            self.assertIn("released", self.run_lines(sh, "release-all"))
            self.assertEqual((pt.value, sh.ledger.active()), (70.0, []))

            self.run_lines(sh, "set av 1 81")
            later = BACnetShell(ledger=PersistentOverrideLedger(path))
            self.assertIn("skipping 1", self.run_lines(later, "release_all"))
            self.assertEqual(pt.value, 81.0)
            self.run_lines(later, "release-all all")
            self.assertEqual((pt.value, later.ledger.active()), (70.0, []))

            later.target_ip, later.port = "127.0.0.1", d.port
            self.assertIn("error: release after 1 to 480", self.run_lines(later, "set av 1 82 for 999"))
            self.assertIn("error: something is missing", self.run_lines(later, "set av"))
            self.assertIn("released in 30 min", self.run_lines(later, "set av 1 82 for 30"))
            self.assertIn("s left", self.run_lines(later, "ledger"))
            self.assertEqual(pt.value, 82.0)
            later.timer.close()  # quitting
            self.assertEqual((pt.value, later.ledger.active()), (70.0, []))


if __name__ == "__main__":
    unittest.main()
