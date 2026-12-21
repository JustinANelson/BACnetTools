"""Tests for OverrideLedger, profiles, topology/BBMD audit, checklist, shell, and zipapp."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from bacnet_tools.bip.client import poll_log
from bacnet_tools.checklist import render_checklist_csv, render_checklist_html, sample_checklist
from bacnet_tools.checklist_runner import run_checklist
from bacnet_tools.ledger import OverrideLedger
from bacnet_tools.profiles import delete_profile, list_profiles, load_profile, save_profile
from bacnet_tools.shell import BACnetShell
from bacnet_tools.topology import audit_bbmds, build_topology, render_topology_mermaid, render_topology_svg


class OverrideLedgerTests(unittest.TestCase):
    def test_record_release_and_csv(self):
        led = OverrideLedger()
        e1 = led.record(ts_iso="2026-12-21T10:00:00Z", target="192.168.10.21", obj_type="av", instance=1, new_value=72.5)
        e2 = led.record(ts_iso="2026-12-21T10:01:00Z", target="192.168.10.21", obj_type="bv", instance=2, new_value="1,manual")
        self.assertEqual(len(led.active()), 2)
        self.assertTrue(led.mark_released(e1["id"]))
        self.assertEqual(len(led.active()), 1)
        self.assertEqual(led.active()[0]["id"], e2["id"])
        csv_text = led.to_csv()
        self.assertIn('"1,manual"', csv_text)
        self.assertTrue(csv_text.startswith("id,ts_iso,transport"))


class ProfileTests(unittest.TestCase):
    def test_save_load_list_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_profile("Site A", {"target_ip": "10.1.1.5", "port": 47808}, base_dir=tmp)
            items = list_profiles(base_dir=tmp)
            self.assertEqual(len(items), 1)
            self.assertEqual(load_profile("Site A", base_dir=tmp)["target_ip"], "10.1.1.5")
            self.assertTrue(delete_profile("Site A", base_dir=tmp))
            self.assertEqual(list_profiles(base_dir=tmp), [])


class TopologyTests(unittest.TestCase):
    def test_bbmd_audit_and_renders(self):
        bdt_map = {
            "10.0.1.2": [{"ip": "10.0.1.2", "port": 47808, "mask": "255.255.255.0"}, {"ip": "10.0.2.2", "port": 47808, "mask": "255.255.255.0"}],
            "10.0.1.3": [{"ip": "10.0.1.3", "port": 47808, "mask": "255.255.255.0"}],
            "10.0.2.2": [],  # missing self AND asymmetric with 10.0.1.2
        }
        findings = audit_bbmds(bdt_map)
        codes = {f["code"] for f in findings}
        self.assertTrue({"bbmd-missing-self", "bbmd-duplicate-subnet", "bbmd-asymmetric-bdt"} <= codes, codes)

        topo = build_topology(
            routers=[{"ip": "10.0.1.1", "networks": [2001]}],
            devices=[{"instance": 1001, "ip": "10.0.1.10", "snet": 2001, "sadr": "0a"}],
            bdt_map=bdt_map,
        )
        mmd = render_topology_mermaid(topo)
        self.assertIn("flowchart LR", mmd)
        self.assertIn("BDT", mmd)
        svg = render_topology_svg(topo)
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.endswith("</svg>"))


class ChecklistTests(unittest.TestCase):
    def test_run_checklist_and_reports(self):
        state = {"val": 50.0}

        def fake_read(_ip, ot, inst, _pid, **_kw):
            return {"ok": True, "value": state["val"]}

        def fake_write(_ip, ot, inst, val, value_type=None, **_kw):
            state["val"] = 20.0 if val == 0 else (150.0 if val == 100 else state["val"])
            return {"ok": True}

        plan = sample_checklist()
        rep = run_checklist(plan, read_fn=fake_read, write_fn=fake_write, sleep_fn=lambda _s: None)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["passed"], rep["total"])
        self.assertIn("PASS", render_checklist_html(rep))
        self.assertIn("PASS", render_checklist_csv(rep))


class PollLogAndShellTests(unittest.TestCase):
    def test_poll_log_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "trend.csv"
            rows = poll_log(
                "127.0.0.1",
                [(0, 1, 85)],
                str(out),
                count=5,
                interval_s=0,
                max_rows=2,
                read_fn=lambda *_a, **_kw: {"ok": True, "value": 72.0},
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rows, 5)
            self.assertTrue(out.is_file())
            self.assertTrue((Path(tmp) / "trend.1.csv").is_file())
            self.assertTrue((Path(tmp) / "trend.2.csv").is_file())

    def test_shell_use_and_read_only_block(self):
        sh = BACnetShell(read_only=True)
        sh.do_use("192.168.10.21 2001 12")
        self.assertEqual(sh.target_ip, "192.168.10.21")
        self.assertEqual(sh.dnet, 2001)
        buf = io.StringIO()
        with redirect_stdout(buf):
            sh.do_set("av 1 72")
        self.assertIn("read-only", buf.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
