"""Phase 3: simulator -> pcap -> analysis -> compare -> CLI, plus architecture rules."""

import ast
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from bacnet_tools import cli
from bacnet_tools.mstp.analysis import AnalysisConfig, analyze
from bacnet_tools.mstp.compare import compare, render_compare
from bacnet_tools.mstp.report import frames_csv, render_text, timeline_csv
from bacnet_tools.mstp.scenarios import mixed_vendor, siemens_only
from bacnet_tools.mstp.sim import SimConfig, SimNode, simulate
from bacnet_tools.pcapio import encode_pcap, parse_capture_bytes

CFG = AnalysisConfig(vendor_names={7: "Siemens", 2: "Trane", 140: "Viconics"})


def run_analysis(scn, **kw):
    frames = simulate(scn(duration_s=60.0, **kw))
    return analyze(parse_capture_bytes(encode_pcap(frames)).frames, CFG, label=scn.__name__)


class SimulatorTests(unittest.TestCase):
    def test_same_seed_same_capture_different_seed_differs(self):
        a = encode_pcap(simulate(mixed_vendor(seed=5, duration_s=20)))
        b = encode_pcap(simulate(mixed_vendor(seed=5, duration_s=20)))
        c = encode_pcap(simulate(mixed_vendor(seed=6, duration_s=20)))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_timestamps_monotonic_and_frames_valid_when_no_corruption(self):
        frames = simulate(siemens_only(duration_s=20))
        self.assertTrue(all(x.ts_ns <= y.ts_ns for x, y in zip(frames, frames[1:])))
        self.assertTrue(all(f.ok for f in frames))

    def test_needs_two_masters(self):
        with self.assertRaises(ValueError):
            simulate(SimConfig(nodes=[SimNode(1)]))


class ScenarioAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clean = run_analysis(siemens_only)
        cls.mixed = run_analysis(mixed_vendor)

    def test_clean_trunk_is_clean(self):
        s = self.clean["summary"]
        self.assertEqual((s["header_crc_errors"], s["data_crc_errors"]), (0, 0))
        self.assertEqual(self.clean["token"]["failed_passes"], 0)
        self.assertEqual(self.clean["gaps"]["silences_over_t_no_token"], 0)
        self.assertEqual(set(self.clean["groups"]), {"Siemens"})
        bad = {f["code"] for f in self.clean["findings"] if f["severity"] in ("warn", "critical")}
        self.assertFalse(bad - {"high-utilization"}, bad)

    def test_injected_faults_are_found(self):
        codes = {f["code"] for f in self.mixed["findings"]}
        self.assertTrue({"crc-errors", "token-loss", "long-token-hold"} <= codes, codes)

    def test_crc_errors_attributed_to_the_flaky_node(self):
        f = [x for x in self.mixed["findings"] if x["code"] == "data-crc-from-node"]
        self.assertEqual([x["nodes"] for x in f], [[32]])

    def test_vendor_groups_separate_and_third_party_is_slower(self):
        g = self.mixed["groups"]
        self.assertEqual(set(g), {"Siemens", "Trane", "Viconics"})
        self.assertEqual(g["Siemens"]["postponed_pct"], 0)
        self.assertGreater(g["Trane"]["postponed_pct"], 50)
        self.assertGreater(g["Trane"]["app_latency_ms"]["p95"], 5 * g["Siemens"]["app_latency_ms"]["p95"])

    def test_dropout_node_causes_failed_pass_and_ring_changes(self):
        self.assertGreaterEqual(self.mixed["nodes"][32]["failed_passes_to"], 1)
        self.assertGreaterEqual(self.mixed["token"]["ring_changes"], 1)

    def test_absence_does_not_inflate_rotation_time(self):
        # node 32 is away for ~6 s; rotation samples must not span that window
        self.assertLess(self.mixed["token"]["rotation_ms"]["max"], 3000)

    def test_device_inventory_from_i_am(self):
        d = self.mixed["devices"]
        self.assertEqual((d[31]["vendor"], d[31]["instance"]), ("Trane", 1031))
        self.assertEqual(d[32]["vendor"], "Viconics")

    def test_compare_flags_regressions(self):
        c = compare(self.clean, self.mixed)
        rows = {r[0]: r for r in c["overall"]}
        self.assertGreater(rows["Token rotation p95"][3], rows["Token rotation p95"][2])
        self.assertIn("token-loss", c["findings_only_in_b"])
        text = render_compare(c)
        self.assertIn("group: Trane", text)

    def test_results_are_json_serialisable(self):
        json.dumps(self.mixed)


class PfmDiscoveryTests(unittest.TestCase):
    def test_late_joiner_found_by_pfm(self):
        nodes = [SimNode(1), SimNode(2), SimNode(5, absent=((0, 15),))]
        frames = simulate(SimConfig(nodes=nodes, duration_s=40, max_master=10, npoll=5))
        r = analyze(frames)
        self.assertEqual(r["pfm"]["answered"], 1)
        self.assertIn(5, r["summary"]["masters"])
        self.assertEqual(r["token"]["ring_order"], [1, 2, 5])

    def test_pfm_rate_is_set_by_npoll_not_max_master(self):
        def polls(mm, npoll):
            nodes = [SimNode(1), SimNode(2), SimNode(3)]
            fr = simulate(SimConfig(nodes=nodes, duration_s=30, max_master=mm, npoll=npoll))
            return analyze(fr)["pfm"]["sent"]

        self.assertEqual(polls(127, 5), polls(10, 5))
        self.assertGreater(polls(127, 5), 3 * polls(127, 50))

    def test_unanswered_polls_burn_measurable_bus_time(self):
        nodes = [SimNode(1), SimNode(2), SimNode(3)]
        r = analyze(simulate(SimConfig(nodes=nodes, duration_s=30, max_master=127, npoll=2)))
        self.assertGreater(r["pfm"]["unanswered_bus_time_pct"], 5)
        self.assertIn("pfm-overhead", {f["code"] for f in r["findings"]})


class ReportAndCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(a) for a in argv])
        return code, out.getvalue(), err.getvalue()

    def test_render_text_and_csv(self):
        r = run_analysis(mixed_vendor)
        text = render_text(r)
        for needle in ("token rotation", "--- findings ---", "Trane", "token-loss"):
            self.assertIn(needle, text)
        self.assertTrue(timeline_csv(r).startswith("t_s,frames"))
        frames = simulate(siemens_only(duration_s=5))
        self.assertEqual(len(frames_csv(frames).splitlines()), len(frames) + 1)

    def test_simulate_analyze_compare_roundtrip(self):
        a, b = self.dir / "a.pcap", self.dir / "b.pcap"
        self.assertEqual(self.run_cli("simulate", "--scenario", "siemens-only", "--out", a, "--duration", 30)[0], 0)
        self.assertEqual(self.run_cli("simulate", "--scenario", "mixed-vendor", "--out", b, "--duration", 30)[0], 0)
        js, tl = self.dir / "b.json", self.dir / "b.csv"
        code, out, _ = self.run_cli("analyze", b, "--json", js, "--timeline-csv", tl,
                                    "--group", "Siemens=1-30", "--vendor-map", "140=Viconics")
        self.assertEqual(code, 0)
        self.assertIn("Viconics", out)
        saved = json.loads(js.read_text())
        self.assertEqual(saved["nodes"]["1"]["group"], "Siemens")
        self.assertTrue(tl.read_text().startswith("t_s"))
        code, out, _ = self.run_cli("compare", a, js)  # mixes a capture and a saved result
        self.assertEqual(code, 0)
        self.assertIn("Token rotation p95", out)

    def test_csv_command(self):
        a = self.dir / "a.pcap"
        self.run_cli("simulate", "--scenario", "siemens-only", "--out", a, "--duration", 5)
        code, _, _ = self.run_cli("csv", a, "--out", self.dir / "f.csv")
        self.assertEqual(code, 0)
        self.assertTrue((self.dir / "f.csv").read_text().startswith("ts_ns,type"))

    def test_bad_inputs_give_exit_2_not_traceback(self):
        junk = self.dir / "junk.pcap"
        junk.write_bytes(b"nope nope nope nope")
        self.assertEqual(self.run_cli("analyze", junk)[0], 2)
        self.assertEqual(self.run_cli("analyze", self.dir / "missing.pcap")[0], 2)
        self.assertEqual(self.run_cli("analyze", junk, "--group", "oops")[0], 2)

    def test_strict_exit_code_on_critical(self):
        from bacnet_tools import bacnet
        from bacnet_tools.pcapio import write_pcap
        from tests.test_analysis import Bus, ring_cycles

        b = Bus()
        ring_cycles(b, [1, 2], 3)
        b.emit(6, 255, 2, bacnet.encode_i_am(1, 7)).emit(6, 255, 2, bacnet.encode_i_am(2, 7))
        p = self.dir / "c.pcap"
        write_pcap(p, b.frames)
        self.assertEqual(self.run_cli("analyze", p)[0], 0)
        self.assertEqual(self.run_cli("analyze", p, "--strict")[0], 1)

    def test_range_parsing(self):
        self.assertEqual(cli.parse_ranges("1-3,7, 9"), [1, 2, 3, 7, 9])
        with self.assertRaises(ValueError):
            cli.parse_ranges("1-300")


class BipCliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(a) for a in argv])
        return code, out.getvalue(), err.getvalue()

    def test_bip_simulate_analyze_compare_csv_roundtrip(self):
        a, b = self.dir / "bip_a.pcap", self.dir / "bip_b.pcap"
        self.assertEqual(self.run_cli("simulate", "--scenario", "bip-clean", "--out", a, "--duration", 15)[0], 0)
        self.assertEqual(self.run_cli("simulate", "--scenario", "bip-broadcast-storm", "--out", b, "--duration", 15)[0], 0)
        js, tl, csv_out = self.dir / "b.json", self.dir / "b.csv", self.dir / "f.csv"
        code, out, _ = self.run_cli("analyze", b, "--json", js, "--timeline-csv", tl, "--strict")
        self.assertEqual(code, 1)  # duplicate-device-instance is critical
        self.assertIn("broadcast-storm", out)
        self.assertTrue(tl.read_text().startswith("t_s,packets"))
        code, out, _ = self.run_cli("compare", a, js)
        self.assertEqual(code, 0)
        self.assertIn("BACnet/IP Comparison", out)
        self.assertEqual(self.run_cli("csv", a, "--out", csv_out)[0], 0)
        self.assertTrue(csv_out.read_text().startswith("ts_ns,src_ip"))


class ArchitectureTests(unittest.TestCase):
    """AGENTS.md mandate: domain modules stay free of I/O, clocks and randomness."""

    SRC = Path(__file__).resolve().parent.parent / "src" / "bacnet_tools"
    PURE = [
        "bacnet", "decode", "device", "html_report", "snapshot",
        "vendors", "ledger", "topology", "checklist", "pointlist", "functest", "issues", "trend", "cxreport",
        "ede", "startup", "balance", "boxes", "vavtest", "teamsync", "restart",
        "mstp/crc", "mstp/cobs", "mstp/frames", "mstp/framer", "mstp/mstp_node",
        "mstp/analysis", "mstp/compare", "mstp/report", "mstp/monitor",
        "mstp/sim", "mstp/scenarios",
        "bip/bvlc", "bip/foreign", "bip/analysis", "bip/compare", "bip/report",
        "bip/monitor", "bip/sim", "bip/scenarios",
        "siemens/p1", "siemens/p2",
    ]
    FORBIDDEN = {"os", "sys", "socket", "serial", "time", "datetime", "pathlib", "subprocess", "io", "builtins"}
    ADAPTERS = {
        "pcapio", "capture", "cli", "live", "web", "client", "serial_io", "doctor", "adapters",
        "profiles", "checklist_runner", "shell", "ledger_store", "job_store", "job_sync", "job_api", "functest_runner", "group_runner", "vav_runner", "release_timer", "recorder", "restart_runner",
    }

    def imports(self, name):
        tree = ast.parse((self.SRC / f"{name}.py").read_text(encoding="utf-8"))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                if n.level:
                    mods |= {(n.module or a.name).split(".")[0] for a in n.names} if not n.module else {n.module.split(".")[0]}
                else:
                    mods.add((n.module or "").split(".")[0])
        return mods

    def test_domain_modules_have_no_io_or_clock_imports(self):
        for name in self.PURE:
            bad = self.imports(name) & self.FORBIDDEN
            # report.py legitimately uses io.StringIO for CSV text building only
            if name.endswith("/report"):
                bad -= {"io"}
            self.assertFalse(bad, f"{name} imports {bad}")

    def test_domain_does_not_depend_on_adapters(self):
        for name in self.PURE:
            self.assertFalse(self.imports(name) & self.ADAPTERS, name)

    def test_only_simulators_use_randomness_and_it_is_seeded(self):
        for name in self.PURE:
            uses = "random" in self.imports(name)
            self.assertEqual(uses, name in ("mstp/sim", "bip/sim"), name)
        for sim_name in ("mstp/sim", "bip/sim"):
            src = (self.SRC / f"{sim_name}.py").read_text(encoding="utf-8")
            self.assertIn("random.Random(cfg.seed)", src)
            self.assertNotIn("random.random(", src)


if __name__ == "__main__":
    unittest.main()
