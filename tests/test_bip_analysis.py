"""Unit tests for BACnet/IP simulator, analyzer, comparator, and reports."""

import json
import unittest

from bacnet_tools.bip.analysis import BipAnalysisConfig, analyze_bip
from bacnet_tools.bip.compare import compare_bip, render_bip_compare
from bacnet_tools.bip.report import bip_packets_csv, bip_timeline_csv, render_bip_text
from bacnet_tools.bip.scenarios import bip_bbmd_trouble, bip_broadcast_storm, bip_clean
from bacnet_tools.bip.sim import simulate_bip


class BipAnalysisTests(unittest.TestCase):
    def test_simulator_determinism(self):
        a = [p.raw for p in simulate_bip(bip_clean(seed=4, duration_s=15.0))]
        b = [p.raw for p in simulate_bip(bip_clean(seed=4, duration_s=15.0))]
        c = [p.raw for p in simulate_bip(bip_clean(seed=5, duration_s=15.0))]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_clean_lan_has_no_warnings_or_errors(self):
        pkts = simulate_bip(bip_clean(duration_s=20.0))
        r = analyze_bip(pkts, label="clean")
        self.assertEqual(r["protocol"], "bacnet-ip")
        self.assertEqual(r["summary"]["devices"], 4)
        self.assertEqual(r["summary"]["malformed_bvlc"], 0)
        self.assertEqual(r["traffic"]["unanswered_requests"], 0)
        bad = [f for f in r["findings"] if f["severity"] in ("warn", "critical")]
        self.assertEqual(bad, [])
        json.dumps(r)

    def test_broadcast_storm_findings(self):
        pkts = simulate_bip(bip_broadcast_storm(duration_s=20.0))
        r = analyze_bip(pkts, BipAnalysisConfig(slow_response_ms=200.0), label="storm")
        codes = {f["code"] for f in r["findings"]}
        self.assertTrue({"duplicate-device-instance", "broadcast-storm", "slow-responses"} <= codes, codes)
        self.assertTrue(r["devices"][2001]["duplicate"])

    def test_bbmd_trouble_findings(self):
        pkts = simulate_bip(bip_bbmd_trouble(duration_s=25.0))
        r = analyze_bip(pkts, label="bbmd")
        codes = {f["code"] for f in r["findings"]}
        self.assertTrue({"bvlc-nak", "unanswered-requests", "high-error-rate"} <= codes, codes)
        self.assertIn("192.168.10.2", r["bvlc"]["bbmds"])
        self.assertEqual(r["bvlc"]["forwarded_packets"], 1)
        self.assertEqual(r["bvlc"]["foreign_device_registrations"], 3)

    def test_compare_and_reports(self):
        ra = analyze_bip(simulate_bip(bip_clean(duration_s=15.0)), label="clean")
        rb = analyze_bip(simulate_bip(bip_broadcast_storm(duration_s=15.0)), label="storm")
        diff = compare_bip(ra, rb)
        self.assertIn("broadcast-storm", diff["findings_only_in_b"])
        cmp_txt = render_bip_compare(diff)
        self.assertIn("BACnet/IP Comparison", cmp_txt)
        txt = render_bip_text(rb)
        self.assertIn("BACnet/IP Analysis", txt)
        self.assertIn("[CRITICAL] duplicate-device-instance", txt)
        self.assertTrue(bip_timeline_csv(rb).startswith("t_s,packets"))
        pkts = simulate_bip(bip_clean(duration_s=5.0))
        self.assertEqual(len(bip_packets_csv(pkts).splitlines()), len(pkts) + 1)


if __name__ == "__main__":
    unittest.main()
