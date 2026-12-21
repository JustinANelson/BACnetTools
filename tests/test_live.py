"""Phase 8: frame decode, rolling traffic model, live session, web API and monitor CLI."""

import contextlib
import io
import json
import random
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from bacnet_tools import bacnet, cli
from bacnet_tools.decode import decode
from bacnet_tools.mstp.frames import DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY, TOKEN, build_frame, decode_frame
from bacnet_tools.mstp.live import LiveSession, replay_source
from bacnet_tools.mstp.monitor import TrafficLog
from bacnet_tools.mstp.scenarios import mixed_vendor
from bacnet_tools.mstp.sim import simulate
from bacnet_tools.pcapio import encode_pcap, parse_capture_bytes
from bacnet_tools.web import make_server

OBJ_AI1 = ((0 << 22) | 1).to_bytes(4, "big")


def frame(ftype, dst, src, data=b"", ts=0, **kw):
    return decode_frame(build_frame(ftype, dst, src, data, **kw), ts)


def data_frame(npdu_apdu, *, reply=False, src=3, dst=9, ts=0):
    return frame(DATA_EXPECTING_REPLY if reply else DATA_NOT_EXPECTING_REPLY, dst, src, npdu_apdu, ts)


class DecodeTests(unittest.TestCase):
    def test_token_and_poll(self):
        self.assertEqual(decode(frame(TOKEN, 5, 4))["info"], "4 passes token to 5")
        self.assertIn("is 7 a master", decode(frame(1, 7, 4))["info"])

    def test_i_am_with_vendor_override(self):
        d = decode(data_frame(bacnet.encode_i_am(1234, 140)), {140: "Viconics"})
        self.assertEqual((d["service"], d["device_instance"], d["vendor_id"]), ("I-Am", 1234, 140))
        self.assertIn("device,1234", d["info"])
        self.assertIn("Viconics", d["info"])

    def test_who_is_all_and_range(self):
        self.assertIn("all devices", decode(data_frame(bacnet.encode_who_is()))["info"])
        ranged = bacnet.encode_who_is() + b"\x09\x0a\x1a\x01\xf4"
        self.assertIn("Who-Is 10-500", decode(data_frame(ranged))["info"])

    def test_read_property_request_and_ack(self):
        req = decode(data_frame(bacnet.encode_read_property_request(7, 0, 1), reply=True))
        self.assertIn("ReadProperty request #7 analog-input,1 present-value", req["info"])
        self.assertEqual(req["invoke_id"], 7)
        ack = decode(data_frame(bacnet.encode_read_property_ack(7, 0, 1)))
        self.assertIn("ReadProperty ack #7 analog-input,1 present-value = 100", ack["info"])

    def test_write_property_value_and_priority(self):
        apdu = (b"\x01\x04\x00\x05\x09\x0f\x0c" + OBJ_AI1 + b"\x19\x55\x3e\x44" + struct.pack(">f", 72.5)
                + b"\x3f\x49\x08")
        info = decode(data_frame(apdu, reply=True))["info"]
        self.assertIn("WriteProperty request #9 analog-input,1 present-value = 72.5 @priority 8", info)

    def test_read_property_multiple_summary(self):
        body = (b"\x0c" + OBJ_AI1 + b"\x1e\x09\x55\x09\x6f\x1f" + b"\x0c" + OBJ_AI1 + b"\x1e\x09\x4d\x1f")
        info = decode(data_frame(b"\x01\x04\x00\x05\x02\x0e" + body, reply=True))["info"]
        self.assertIn("ReadPropertyMultiple request #2", info)
        self.assertIn("present-value", info)
        self.assertIn("+1 more objects", info)

    def test_error_reject_abort(self):
        err = decode(data_frame(b"\x01\x00\x50\x04\x0c\x91\x02\x91\x20"))["info"]
        self.assertIn("ReadProperty error #4 property / unknown-property", err)
        self.assertIn("Abort #5 reason 4", decode(data_frame(b"\x01\x00\x71\x05\x04"))["info"])
        self.assertIn("Reject #6 reason 9", decode(data_frame(b"\x01\x00\x60\x06\x09"))["info"])

    def test_routed_and_network_messages(self):
        net = decode(data_frame(b"\x01\x80\x01"))
        self.assertIn("I-Am-Router-To-Network", net["info"])
        routed = b"\x01\x20\x00\x05\x01\x03\xff" + b"\x10\x08"
        self.assertIn("[to net 5]", decode(data_frame(routed))["info"])

    def test_damage_is_described_not_raised(self):
        bad_hdr = decode(frame(TOKEN, 1, 2, corrupt_header=True))
        self.assertFalse(bad_hdr["ok"])
        self.assertIn("header CRC bad", bad_hdr["info"])
        bad_data = decode(frame(DATA_NOT_EXPECTING_REPLY, 9, 3, bacnet.encode_i_am(1, 7), corrupt_data=True))
        self.assertIn("data CRC bad", bad_data["info"])

    def test_garbage_payloads_never_raise(self):
        rng = random.Random(1234)
        for _ in range(500):
            payload = bytes([1, rng.choice([0, 4, 0x20, 0x80])]) + bytes(
                rng.randrange(256) for _ in range(rng.randrange(0, 40)))
            for t in (DATA_EXPECTING_REPLY, DATA_NOT_EXPECTING_REPLY, 130, 3):
                self.assertIsInstance(decode(frame(t, 9, 3, payload))["info"], str)

    def test_proprietary_and_reserved(self):
        self.assertIn("proprietary", decode(frame(130, 9, 3, b"abc"))["info"])
        self.assertIn("reserved", decode(frame(40, 9, 3))["info"])


class TrafficLogTests(unittest.TestCase):
    def frames(self):
        return simulate(mixed_vendor(seed=3, duration_s=20))

    def test_deterministic_snapshot(self):
        a, b = TrafficLog(), TrafficLog()
        for f in self.frames():
            a.add(f)
            b.add(f)
        self.assertEqual(a.snapshot(), b.snapshot())

    def test_nodes_services_and_vendor_learned_from_i_am(self):
        log = TrafficLog()
        for f in self.frames():
            log.add(f)
        snap = log.snapshot()
        self.assertGreater(len(snap["nodes"]), 4)
        self.assertIn("ReadProperty", snap["services"])
        vendors = {n["vendor_id"] for n in snap["nodes"] if n["vendor_id"] is not None}
        self.assertTrue({7, 2} <= vendors)
        self.assertEqual(snap["frames"], len(self.frames()))
        self.assertTrue(0 < snap["utilization_pct"] <= 100)

    def test_since_and_ring_buffer(self):
        log = TrafficLog(capacity=10)
        for i in range(25):
            log.add(frame(TOKEN, 2, 1, ts=i * 1_000_000))
        entries, last = log.since(0)
        self.assertEqual((len(entries), last), (10, 25))
        self.assertEqual(entries[0]["seq"], 16)  # gap is visible to the consumer
        self.assertEqual(log.since(25), ([], 25))
        self.assertEqual(len(log.since(20, limit=2)[0]), 2)

    def test_crc_errors_counted_and_node_not_credited_for_bad_header(self):
        log = TrafficLog()
        log.add(frame(TOKEN, 2, 1, ts=0))
        log.add(frame(TOKEN, 2, 77, ts=1, corrupt_header=True))
        snap = log.snapshot()
        self.assertEqual(snap["crc_errors"], 1)
        self.assertEqual([n["mac"] for n in snap["nodes"]], [1])


class SessionAndWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frames = simulate(mixed_vendor(seed=2, duration_s=10))
        cls.session = LiveSession("test", 38400)
        cls.session.ingest(cls.frames)
        cls.srv = make_server(cls.session, "127.0.0.1", 0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.status, r.headers.get_content_type(), r.read()

    def test_index_page(self):
        status, ctype, body = self.get("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertIn(b"BACnetTools Live Monitor", body)

    def test_state(self):
        s = json.loads(self.get("/api/state")[2])
        self.assertEqual(s["frames"], len(self.frames))
        self.assertEqual(s["source"], "test")
        self.assertIsNone(s["error"])

    def test_frames_paging_and_quiet_filter(self):
        first = json.loads(self.get("/api/frames?since=0&limit=5")[2])
        self.assertEqual([f["seq"] for f in first["frames"]], [1, 2, 3, 4, 5])
        nxt = json.loads(self.get(f"/api/frames?since={first['last']}&limit=3")[2])
        self.assertEqual(nxt["frames"][0]["seq"], 6)
        quiet = json.loads(self.get("/api/frames?since=0&limit=5000&hide_quiet=1")[2])
        self.assertTrue(quiet["frames"])
        self.assertTrue(all(f["type_id"] not in (0, 1) for f in quiet["frames"]))
        self.assertEqual(json.loads(self.get("/api/frames?since=abc&limit=zz")[2])["frames"][0]["seq"], 1)

    def test_export_roundtrips_to_same_frames(self):
        status, _, body = self.get("/api/export.pcap")
        self.assertEqual(status, 200)
        got = parse_capture_bytes(body).frames
        self.assertEqual(len(got), len(self.frames))
        self.assertEqual(got[100].raw, self.frames[100].raw)

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/nope")
        self.assertEqual(cm.exception.code, 404)


class ReplayAndCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pcap = Path(self.tmp.name) / "s.pcap"
        self.pcap.write_bytes(encode_pcap(simulate(mixed_vendor(seed=4, duration_s=10))))
        self.n = len(parse_capture_bytes(self.pcap.read_bytes()).frames)

    def tearDown(self):
        self.tmp.cleanup()

    def test_replay_session_ingests_everything(self):
        s = LiveSession("replay")
        s.start(replay_source(str(self.pcap), speed=0))
        s.thread.join(10)
        self.assertTrue(s.finished)
        self.assertIsNone(s.error)
        self.assertEqual(s.snapshot()["frames"], self.n)

    def test_loop_keeps_timestamps_increasing(self):
        s = LiveSession("replay")
        s.start(replay_source(str(self.pcap), speed=0, loop=True))
        while s.snapshot()["frames"] < 2 * self.n + 5:
            threading.Event().wait(0.01)
        s.stop()
        entries, _ = s.entries_since(0, 1_000_000)
        ts = [e["ts_ns"] for e in entries]
        self.assertEqual(ts, sorted(ts))

    def test_source_failure_surfaces_on_session(self):
        s = LiveSession("x")

        def boom(session):
            raise RuntimeError("adapter unplugged")

        s.start(boom)
        s.thread.join(5)
        self.assertIn("adapter unplugged", s.snapshot()["error"])

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_monitor_hides_housekeeping_by_default(self):
        rc, out, err = self.run_cli("mstp", "monitor", "--replay", str(self.pcap), "--speed", "0")
        self.assertEqual(rc, 0)
        self.assertIn("ReadProperty request", out)
        self.assertNotIn("passes token", out)
        self.assertIn("token/poll frames hidden", err)
        _, all_out, _ = self.run_cli("mstp", "monitor", "--replay", str(self.pcap), "--speed", "0", "--all")
        self.assertIn("passes token", all_out)

    def test_monitor_mac_filter_and_record(self):
        rec = Path(self.tmp.name) / "rec.pcap"
        rc, out, _ = self.run_cli("mstp", "monitor", "--replay", str(self.pcap), "--speed", "0", "--mac", "3",
                                  "--record", str(rec))
        self.assertEqual(rc, 0)
        lines = [ln for ln in out.splitlines() if ln.strip()]
        self.assertTrue(lines)
        for ln in lines:
            cols = ln.split()  # time, src, "->", dst, ...
            self.assertIn("3", (cols[1], cols[3]), ln)
        self.assertEqual(len(parse_capture_bytes(rec.read_bytes()).frames), self.n)

    def test_source_arguments_are_validated(self):
        rc, _, err = self.run_cli("mstp", "monitor")
        self.assertEqual(rc, 2)
        self.assertIn("exactly one source", err)


if __name__ == "__main__":
    unittest.main()
