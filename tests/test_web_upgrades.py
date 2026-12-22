"""Integration tests for Web UI backend upgrades: safe-mode, ledger, SSE, compare, topology, profiles, Siemens."""

import base64
import http.client
import json
import tempfile
import threading
import unittest

from bacnet_tools.bip.scenarios import bip_clean
from bacnet_tools.bip.sim import simulate_bip
from bacnet_tools.pcapio import encode_bip_pcap
from bacnet_tools.web import WorkbenchManager, make_server


def _req(port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/api/token")
        headers = {"X-BACnet-Token": json.loads(conn.getresponse().read())["token"]}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw) if raw else {}
    finally:
        conn.close()


class WebUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.mgr = WorkbenchManager(read_only=False)
        self.srv = make_server(self.mgr, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_safe_mode_blocks_mutating_endpoints_with_403(self):
        st, body = _req(self.port, "POST", "/api/safe-mode", {"read_only": True})
        self.assertEqual(st, 200)
        self.assertTrue(body["read_only"])

        st, body = _req(self.port, "POST", "/api/ip/write", {"target_ip": "127.0.0.1", "obj_type": "av", "instance": 1, "value": 72})
        self.assertEqual(st, 403)
        self.assertIn("Read-Only", body["error"])

    def test_locked_read_only_cannot_be_unlocked(self):
        srv = make_server(None, "127.0.0.1", 0, read_only=True)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            st, body = _req(port, "POST", "/api/safe-mode", {"read_only": False})
            self.assertEqual(st, 403)
            self.assertIn("locked", body["error"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ledger_endpoints(self):
        self.mgr.ledger.record(ts_iso="2026-12-21T10:00:00Z", target="127.0.0.1", obj_type="av", instance=1, new_value=72.0)
        st, body = _req(self.port, "GET", "/api/ledger")
        self.assertEqual(st, 200)
        self.assertEqual(body["active_count"], 1)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ledger.csv")
            resp = conn.getresponse()
            csv_txt = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("127.0.0.1", csv_txt)
        finally:
            conn.close()

    def test_sse_stream_endpoint(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/frames/stream?max_events=1")
            resp = conn.getresponse()
            data = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))
            self.assertTrue(len(data) > 0)
        finally:
            conn.close()

    def test_compare_scenarios_and_files(self):
        st, body = _req(self.port, "POST", "/api/analyze/compare", {
            "scenario_a": "siemens-only", "scenario_b": "mixed-vendor", "duration_s": 15.0,
        })
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["protocol"], "mstp")

        raw = encode_bip_pcap(simulate_bip(bip_clean(seed=1, duration_s=10.0)))
        b64 = base64.b64encode(raw).decode("ascii")
        st, body = _req(self.port, "POST", "/api/analyze/compare", {
            "a_b64": b64, "b_b64": b64, "label_a": "a.pcap", "label_b": "b.pcap",
        })
        self.assertEqual(st, 200)
        self.assertEqual(body["protocol"], "bacnet-ip")

    def test_topology_and_siemens_endpoints(self):
        st, body = _req(self.port, "POST", "/api/ip/topology", {
            "routers": [{"ip": "10.0.0.1", "networks": [100]}],
            "devices": [{"instance": 500, "ip": "10.0.0.2", "snet": 100, "sadr": "05"}],
            "bdt_map": {"10.0.0.1": [{"ip": "10.0.0.1", "port": 47808, "mask": "255.255.255.0"}]},
        })
        self.assertEqual(st, 200)
        self.assertTrue(body["svg"].startswith("<svg"))
        self.assertIn("flowchart LR", body["mermaid"])

        st, body = _req(self.port, "POST", "/api/siemens/p1/analyze", {"jsonl": "", "baud": 4800})
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])

        st, body = _req(self.port, "POST", "/api/siemens/p2/scan", {"targets": [], "timeout": 0.1})
        self.assertEqual(st, 200)
        self.assertEqual(body["hosts"], [])

    def test_profiles_crud_via_api(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("BACNET_TOOLS_HOME")
            os.environ["BACNET_TOOLS_HOME"] = tmp
            try:
                st, body = _req(self.port, "POST", "/api/profiles", {"name": "TestSite", "data": {"target_ip": "10.0.0.9"}})
                self.assertEqual(st, 200)
                st, body = _req(self.port, "GET", "/api/profiles")
                self.assertEqual(st, 200)
                self.assertEqual(len(body["profiles"]), 1)
                st, body = _req(self.port, "DELETE", "/api/profiles?name=TestSite")
                self.assertEqual(st, 200)
                self.assertTrue(body["ok"])
            finally:
                if old is None:
                    os.environ.pop("BACNET_TOOLS_HOME", None)
                else:
                    os.environ["BACNET_TOOLS_HOME"] = old


if __name__ == "__main__":
    unittest.main()
