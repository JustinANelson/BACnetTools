"""Phase 2: analysis on hand-built frame sequences with known ground truth."""

import unittest

from bacnet_tools import bacnet
from bacnet_tools.mstp.analysis import AnalysisConfig, analyze, summarize
from bacnet_tools.mstp.frames import build_frame, decode_frame

BAUD = 38400
MS = 1_000_000
T0 = 1_000_000_000_000


class Bus:
    """Builds a timed frame list. Each emit() lands `gap_ms` after the previous frame ends."""

    def __init__(self):
        self.t = T0
        self.frames = []

    def emit(self, ftype, dst, src, data=b"", gap_ms=1.0, **kw):
        self.t += int(gap_ms * MS)
        raw = build_frame(ftype, dst, src, data, **kw)
        self.frames.append(decode_frame(raw, self.t))
        self.t += len(raw) * 10 * 1_000_000_000 // BAUD
        return self

    def token(self, src, dst, gap_ms=1.0):
        return self.emit(0, dst, src, gap_ms=gap_ms)


def ring_cycles(bus, order, cycles, gap_ms=1.0):
    for _ in range(cycles):
        for a, b in zip(order, order[1:] + order[:1]):
            bus.token(a, b, gap_ms)


class SummarizeTests(unittest.TestCase):
    def test_nearest_rank(self):
        s = summarize([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual((s["min"], s["p50"], s["p95"], s["max"], s["n"]), (1, 5, 10, 10, 10))

    def test_empty(self):
        self.assertEqual(summarize([]), {"n": 0})


class TokenRingTests(unittest.TestCase):
    def test_rotation_ring_order_and_masters(self):
        b = Bus()
        ring_cycles(b, [1, 2, 3], 10)
        r = analyze(b.frames)
        self.assertEqual(r["summary"]["masters"], [1, 2, 3])
        self.assertEqual(r["token"]["ring_order"], [1, 2, 3])
        self.assertEqual(r["token"]["ring_changes"], 0)
        # token frame = 8 bytes = 80 bits = 2.083 ms + 1 ms gap; 3 hops per rotation
        self.assertAlmostEqual(r["token"]["rotation_ms"]["p50"], 3 * (8 * 10 / BAUD * 1000 + 1.0), places=1)

    def test_empty_capture(self):
        self.assertTrue(analyze([])["empty"])

    def test_failed_pass_and_retry(self):
        b = Bus()
        ring_cycles(b, [1, 2, 3], 3)
        b.token(1, 2).token(1, 2, gap_ms=20)  # 2 never answers, 1 retries...
        b.token(1, 3, gap_ms=20)  # ...then skips to 3
        b.token(3, 1)
        r = analyze(b.frames)
        self.assertEqual(r["nodes"][2]["token_retries_to"], 1)
        self.assertEqual(r["nodes"][2]["failed_passes_to"], 1)
        self.assertEqual(r["token"]["failed_passes"], 1)
        self.assertEqual(r["token"]["ring_changes"], 1)

    def test_failed_pass_finding_when_rate_high(self):
        b = Bus()
        for _ in range(6):
            b.token(1, 2).token(1, 3, gap_ms=20)  # node 2 never takes the token
            b.token(3, 1)
        r = analyze(b.frames)
        self.assertIn("token-pass-failures", {f["code"] for f in r["findings"]})

    def test_hold_time_and_data_frames_per_turn(self):
        b = Bus()
        b.token(1, 2)
        b.emit(6, 3, 2, bacnet.encode_i_am(5, 7), gap_ms=2.0)
        b.emit(6, 3, 2, bacnet.encode_i_am(5, 7), gap_ms=2.0)
        b.token(2, 1, gap_ms=3.0)
        b.token(1, 2)
        r = analyze(b.frames)
        n2 = r["nodes"][2]
        self.assertEqual(n2["max_data_frames_per_turn"], 2)
        self.assertEqual(n2["token_hold_ms"]["n"], 1)
        self.assertGreater(n2["token_hold_ms"]["max"], 7.0)
        self.assertAlmostEqual(n2["token_turnaround_ms"]["min"], 2.0, places=1)

    def test_silence_detected_as_token_loss(self):
        b = Bus()
        ring_cycles(b, [1, 2], 5)
        b.token(1, 2, gap_ms=650)
        ring_cycles(b, [2, 1], 3)
        r = analyze(b.frames)
        self.assertEqual(r["gaps"]["silences_over_t_no_token"], 1)
        self.assertGreaterEqual(r["gaps"]["longest_silences"][0]["silence_ms"], 649)
        self.assertIn("token-loss", {f["code"] for f in r["findings"]})

    def test_unexpected_third_party_after_token(self):
        b = Bus()
        ring_cycles(b, [1, 2], 3)
        b.token(1, 2).emit(6, 1, 9, bacnet.encode_who_is())  # node 9 talks out of turn
        r = analyze(b.frames)
        self.assertEqual(r["summary"]["unexpected_token_sources"], 1)


class PfmTests(unittest.TestCase):
    def test_answered_and_unanswered_poll(self):
        b = Bus()
        ring_cycles(b, [1, 2], 2)
        b.emit(1, 5, 1).emit(2, 1, 5)  # answered
        b.emit(1, 6, 1)  # unanswered...
        b.token(1, 2)  # ...next frame is something else
        r = analyze(b.frames)
        self.assertEqual((r["pfm"]["sent"], r["pfm"]["answered"], r["pfm"]["unanswered"]), (2, 1, 1))
        self.assertEqual(r["pfm"]["max_master_estimate"], {1: 6})

    def test_pfm_overhead_finding(self):
        b = Bus()
        for addr in range(10, 40):
            b.emit(1, addr, 1, gap_ms=21)  # each poll followed by ~Tusage_timeout of silence
        b.token(1, 2)
        r = analyze(b.frames)
        self.assertGreater(r["pfm"]["unanswered_bus_time_pct"], 90)
        self.assertIn("pfm-overhead", {f["code"] for f in r["findings"]})

    def test_answered_polls_cost_nothing(self):
        b = Bus()
        ring_cycles(b, [1, 2], 5)
        for addr in range(10, 20):
            b.emit(1, addr, 1).emit(2, 1, addr)
        r = analyze(b.frames)
        self.assertEqual(r["pfm"]["unanswered_bus_time_pct"], 0)


class RequestReplyTests(unittest.TestCase):
    def test_immediate_postponed_and_missing_reply(self):
        b = Bus()
        req = bacnet.encode_read_property_request
        ack = bacnet.encode_read_property_ack
        b.token(1, 2)
        b.emit(5, 7, 2, req(1, 0, 1)).emit(6, 2, 7, ack(1, 0, 1), gap_ms=5)  # immediate
        b.emit(5, 7, 2, req(2, 0, 1)).emit(7, 2, 7, gap_ms=3)  # postponed
        b.emit(5, 7, 2, req(3, 0, 1)).token(2, 1, gap_ms=260)  # no reply
        b.token(1, 7)
        b.emit(6, 2, 7, ack(2, 0, 1), gap_ms=50)  # real answer to #2, later
        r = analyze(b.frames)
        n7 = r["nodes"][7]
        self.assertEqual((n7["der_received"], n7["immediate_replies"], n7["postponed_replies"], n7["no_reply"]),
                         (3, 1, 1, 1))
        self.assertAlmostEqual(n7["reply_latency_ms"]["min"], 3.0, places=1)
        self.assertEqual(n7["app_requests"], 3)
        self.assertEqual(n7["app_latency_ms"]["n"], 2)  # #1 and #2 answered
        self.assertGreater(n7["app_latency_ms"]["max"], 50)

    def test_app_timeout_counts_only_old_requests(self):
        b = Bus()
        req = bacnet.encode_read_property_request
        b.token(1, 2)
        for inv in range(6):
            b.emit(5, 7, 2, req(inv, 0, 1)).token(2, 1, gap_ms=5).token(1, 2)
        ring_cycles(b, [1, 2], 800)  # >3 s of further traffic
        r = analyze(b.frames)
        self.assertEqual(r["nodes"][7]["app_unanswered"], 6)
        self.assertIn("app-timeouts", {f["code"] for f in r["findings"]})

    def test_services_counted_by_name(self):
        b = Bus()
        b.token(1, 2).emit(5, 7, 2, bacnet.encode_read_property_request(1, 0, 1))
        r = analyze(b.frames)
        self.assertEqual(r["traffic"]["services_by_node"][2], {"ReadProperty": 1})


class ErrorTests(unittest.TestCase):
    def test_errors_clustered_on_one_token_holder(self):
        b = Bus()
        for _ in range(8):
            ring_cycles(b, [1, 2, 3], 4)
            b.token(1, 3)
            b.emit(6, 1, 3, b"\x01\x00junk", corrupt_data=True, gap_ms=2)
            b.token(3, 1)
        r = analyze(b.frames)
        codes = {f["code"] for f in r["findings"]}
        self.assertIn("crc-errors", codes)
        self.assertIn("errors-cluster-on-node", codes)
        self.assertIn("data-crc-from-node", codes)
        self.assertEqual(r["summary"]["data_crc_errors"], 8)
        self.assertEqual(r["nodes"][3]["data_crc_errors_sent"], 8)

    def test_header_error_after_token_is_garbled_not_failed(self):
        b = Bus()
        ring_cycles(b, [1, 2], 2)
        b.token(1, 2).emit(6, 1, 2, corrupt_header=True, gap_ms=2).token(1, 2, gap_ms=20)
        r = analyze(b.frames)
        self.assertEqual(r["summary"]["header_crc_errors"], 1)
        self.assertEqual(r["nodes"][2]["failed_passes_to"], 0)

    def test_clean_bus_has_no_critical_findings(self):
        b = Bus()
        ring_cycles(b, [1, 2, 3], 20, gap_ms=3.0)
        r = analyze(b.frames)
        self.assertEqual([f for f in r["findings"] if f["severity"] != "info"], [])


class DeviceInventoryTests(unittest.TestCase):
    def iam(self, b, mac, instance, vendor):
        b.emit(6, 255, mac, bacnet.encode_i_am(instance, vendor))

    def test_vendor_grouping_and_custom_names(self):
        b = Bus()
        ring_cycles(b, [1, 2], 2)
        self.iam(b, 1, 101, 7)
        self.iam(b, 2, 102, 140)
        cfg = AnalysisConfig(vendor_names={7: "Siemens", 140: "Viconics"})
        r = analyze(b.frames, cfg)
        self.assertEqual(r["nodes"][1]["group"], "Siemens")
        self.assertEqual(r["nodes"][2]["group"], "Viconics")
        self.assertEqual(r["devices"][2]["instance"], 102)

    def test_explicit_group_overrides_vendor(self):
        b = Bus()
        ring_cycles(b, [1, 2], 2)
        self.iam(b, 1, 101, 7)
        r = analyze(b.frames, AnalysisConfig(groups={1: "floor3"}))
        self.assertEqual(r["nodes"][1]["group"], "floor3")

    def test_address_collision_detected(self):
        b = Bus()
        ring_cycles(b, [1, 2], 2)
        self.iam(b, 2, 102, 7)
        self.iam(b, 2, 999, 2)
        r = analyze(b.frames)
        crit = [f for f in r["findings"] if f["code"] == "address-collision"]
        self.assertEqual(len(crit), 1)
        self.assertEqual(crit[0]["severity"], "critical")
        self.assertEqual(r["findings"][0]["severity"], "critical")  # sorted first

    def test_who_is_storm(self):
        b = Bus()
        for _ in range(40):
            b.emit(6, 255, 1, bacnet.encode_who_is())
        r = analyze(b.frames)
        self.assertIn("who-is-storm", {f["code"] for f in r["findings"]})


class TimingConfigTests(unittest.TestCase):
    def test_wrong_baud_shows_timestamp_overlaps(self):
        b = Bus()
        ring_cycles(b, [1, 2, 3], 30, gap_ms=0.1)
        ok = analyze(b.frames, AnalysisConfig(baud=38400))
        slow = analyze(b.frames, AnalysisConfig(baud=9600))
        self.assertEqual(ok["gaps"]["timestamp_overlaps"], 0)
        self.assertGreater(slow["gaps"]["timestamp_overlaps"], 0)
        self.assertIn("timestamp-jitter", {f["code"] for f in slow["findings"]})

    def test_utilization_scales_with_baud(self):
        b = Bus()
        ring_cycles(b, [1, 2], 50, gap_ms=1.0)
        u38 = analyze(b.frames, AnalysisConfig(baud=38400))["summary"]["utilization_pct"]
        u76 = analyze(b.frames, AnalysisConfig(baud=76800))["summary"]["utilization_pct"]
        self.assertGreater(u38, u76)  # same bytes take twice the wire time at half the rate

    def test_timeline_buckets(self):
        b = Bus()
        ring_cycles(b, [1, 2], 400, gap_ms=5.0)
        tl = analyze(b.frames, AnalysisConfig(timeline_bucket_s=1.0))["timeline"]
        self.assertGreater(len(tl), 2)
        self.assertEqual(sum(x["frames"] for x in tl), len(b.frames))


if __name__ == "__main__":
    unittest.main()
