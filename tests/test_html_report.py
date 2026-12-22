"""Tests for standalone offline HTML diagnostic report and Workbench Web UI endpoints."""

import json
import threading
import unittest
import urllib.request

from bacnet_tools.bip.analysis import analyze_bip
from bacnet_tools.bip.scenarios import bip_broadcast_storm
from bacnet_tools.bip.sim import simulate_bip
from bacnet_tools.html_report import render_html_report
from bacnet_tools.mstp.analysis import analyze
from bacnet_tools.mstp.scenarios import mixed_vendor
from bacnet_tools.mstp.sim import simulate
from bacnet_tools.pcapio import encode_bip_pcap
from bacnet_tools.web import WorkbenchManager, make_server


class HtmlReportTests(unittest.TestCase):
    def test_mstp_and_bip_html_reports_are_offline_and_complete(self):
        mstp_res = analyze(simulate(mixed_vendor(duration_s=20.0)), label="mstp-mixed")
        h_mstp = render_html_report(mstp_res)
        self.assertIn("BACnet MS/TP", h_mstp)
        self.assertIn("<svg", h_mstp)
        self.assertNotIn("https://", h_mstp)
        self.assertNotIn("http://", h_mstp)

        bip_res = analyze_bip(simulate_bip(bip_broadcast_storm(duration_s=15.0)), label="bip-storm")
        h_bip = render_html_report(bip_res)
        self.assertIn("BACnet/IP", h_bip)
        self.assertIn("duplicate-device-instance", h_bip)
        self.assertIn("<svg", h_bip)
        self.assertNotIn("https://", h_bip)
        self.assertNotIn("http://", h_bip)


class WorkbenchWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mgr = WorkbenchManager(None)
        cls.srv = make_server(cls.mgr, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.mgr.stop_session()
        cls.srv.shutdown()
        cls.srv.server_close()

    def _req(self, path, method="GET", body=None, ctype="application/json"):
        req = urllib.request.Request(self.base + path, data=body, method=method)
        if body is not None:
            req.add_header("Content-Type", ctype)
            req.add_header("X-BACnet-Token", self.mgr.token)
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers.get_content_type(), r.read()

    def test_static_assets_and_doctor(self):
        self.assertEqual(self._req("/styles.css")[0], 200)
        self.assertEqual(self._req("/app.js")[0], 200)
        st, _, raw = self._req("/api/doctor")
        self.assertEqual(st, 200)
        doc = json.loads(raw)
        self.assertIn("network", doc)
        st_n, _, raw_n = self._req("/api/network")
        self.assertEqual(st_n, 200)
        self.assertIn("interfaces", json.loads(raw_n))

    def test_scenario_upload_and_html_report(self):
        _, _, raw = self._req("/api/analyze/scenario", "POST", json.dumps({"scenario": "bip-clean", "duration_s": 10}).encode())
        res = json.loads(raw)
        self.assertEqual(res["protocol"], "bacnet-ip")

        pkts = simulate_bip(bip_broadcast_storm(duration_s=10.0))
        _, _, raw_up = self._req("/api/analyze/upload?label=up.pcap", "POST", encode_bip_pcap(pkts), ctype="application/octet-stream")
        up = json.loads(raw_up)
        self.assertEqual(up["label"], "up.pcap")

        st, ctype, html_raw = self._req("/api/report.html")
        self.assertEqual((st, ctype), (200, "text/html"))
        self.assertIn(b"up.pcap", html_raw)

    def test_start_and_stop_virtual_sessions(self):
        _, _, raw = self._req("/api/session/start", "POST", json.dumps({"mode": "bip-virtual"}).encode())
        self.assertTrue(json.loads(raw)["ok"])
        _, _, raw_st = self._req("/api/state")
        self.assertEqual(json.loads(raw_st)["protocol"], "bacnet-ip")
        _, _, raw_stop = self._req("/api/session/stop", "POST", b"{}")
        self.assertTrue(json.loads(raw_stop)["ok"])


if __name__ == "__main__":
    unittest.main()
