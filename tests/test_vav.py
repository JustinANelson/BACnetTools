"""Automatic VAV damper and reheat valve tests."""

import time
import unittest
from unittest import mock

from bacnet_tools import device as dv
from bacnet_tools import functest_runner, job_api, vav_runner, vavtest
from tests.test_job_checkout import HEAD, JobCase

P = dv.BacnetPoint
LIMITS = vavtest.clean_settings({})


def point(kind, instance=1, **kw):
    return {"name": f"{kind}-{instance}", "obj_type": kind, "instance": instance, **kw}


class VavRuleTests(unittest.TestCase):
    def test_limits_are_checked_and_follow_the_units(self):
        self.assertEqual((LIMITS["at_once"], LIMITS["rise"], LIMITS["damper"]), (4, 10, True))
        self.assertEqual(vavtest.clean_settings({"rise": ""}, celsius=True)["rise"], 5)
        self.assertEqual(vavtest.clean_settings({"rise": "8", "reheat": False}, celsius=True)["rise"], 8)
        for bad in ({"at_once": 0}, {"at_once": 21}, {"stroke": 5}, {"minutes": "x"}, {"leak": -1}):
            with self.assertRaises(ValueError):
                vavtest.clean_settings(bad)
        boxes = [{"points": {"discharge": {"units": u}}} for u in ("°C", "degC", "degF")]
        self.assertEqual((vavtest.uses_celsius(boxes), vavtest.uses_celsius(boxes[1:]), vavtest.uses_celsius([])), (True, False, False))

    def test_open_and_closed_values(self):
        self.assertEqual(vavtest.at_percent(point("AO"), 50), 50)
        self.assertEqual(vavtest.at_percent(point("AO", min=0, max=10), 50), 5)
        self.assertEqual([vavtest.at_percent(point("BO"), x) for x in (0, 50, 100)], [0, 1, 1])
        self.assertEqual(vavtest.to_percent(point("AI", min=2, max=10), 6), 50)

    def test_what_each_box_can_be_tested_for(self):
        full = {"damper": point("AO"), "position": point("AI"), "reheat": point("AO", 2), "discharge": point("AI", 2)}
        self.assertEqual([vavtest.problem(p, full) for p in vavtest.PARTS], ["", ""])
        for part, gone, want in (("damper", "damper", "damper command"), ("damper", "position", "position or airflow"),
                                 ("reheat", "reheat", "no reheat valve"), ("reheat", "discharge", "discharge air")):
            self.assertIn(want, vavtest.problem(part, {k: v for k, v in full.items() if k != gone}))
        self.assertIn("multi-state", vavtest.problem("reheat", {**full, "reheat": point("MSO")}))

    def damper(self, design=None, **kw):
        r = {"open_position": 99, "open_flow": 800, "closed_position": 1, "closed_flow": 10, **kw}
        return "; ".join(vavtest.judge_damper(LIMITS, r, design))

    def test_judging_a_damper(self):
        self.assertEqual(self.damper(800), "")
        self.assertEqual(self.damper(open_position=None, closed_position=None), "")
        self.assertIn("position is 60%", self.damper(open_position=60))
        self.assertIn("position is 30%", self.damper(closed_position=30))
        self.assertIn("80% of design 1000", self.damper(1000))
        self.assertIn("no airflow", self.damper(open_flow=0, closed_flow=0))
        self.assertIn("50% of the airflow when open", self.damper(closed_flow=400))
        self.assertIn("wrong way", self.damper(open_position=0, closed_position=100, open_flow=5, closed_flow=800))

    def test_airflow_is_compared_with_its_own_setpoint(self):
        def judge(flow, target):
            return self.damper(auto_flow=flow, auto_setpoint=target)

        self.assertEqual([judge(*x) for x in ((330, 320), (30, 20), (40, 0))], ["", "", ""])  # small errors at small airflows are let go
        self.assertIn("in automatic the airflow is 400, but its setpoint is 320", judge(400, 320))
        self.assertIn("setpoint is 0", judge(200, 0))
        skip = lambda a, b: vavtest.setpoint_skip({"flow": point("AI", units=a), "flow_sp": point("AV", units=b)})  # noqa: E731
        self.assertEqual((skip("cfm", "CFM"), skip("cfm", "")), ("", ""))
        self.assertIn("cfm but its setpoint is in %", skip("cfm", "%"))
        self.assertIn("no airflow setpoint", vavtest.setpoint_skip({"flow": point("AI")}))

    def test_judging_a_valve(self):
        def judge(start, hot, end=None):
            return "; ".join(vavtest.judge_reheat(LIMITS, {"start": start, "hot": hot, "end": end}))

        self.assertEqual(judge(55, 90, 58), "")
        self.assertIn("only went from 55 to 60", judge(55, 60))
        self.assertIn("backwards", judge(95, 60))
        self.assertIn("still 85", judge(55, 90, 85))

    def test_a_new_address_means_testing_again(self):
        points = {"damper": point("AO"), "position": point("AI")}
        done = {"controller": "V1", "part": "damper", "outcome": "pass", "basis": vavtest.basis("damper", points)}
        self.assertEqual(vavtest.vav_rows([{"name": "V1", "points": points}], [done])[0]["status"], "pass")
        rows = vavtest.vav_rows([{"name": "V1", "points": {**points, "damper": point("AO", 9)}}, {"name": "X", "points": {"room": point("AI")}}], [done])
        self.assertEqual([(r["controller"], r["part"], r["status"]) for r in rows], [("V1", "damper", "retest"), ("V1", "reheat", "untested")])
        self.assertEqual(len(vavtest.counted(rows)), 1)  # the valve test is not possible here
        self.assertEqual(vavtest.counted(vavtest.vav_rows([{"name": "V1", "points": points}], [])), [])


class VavRunTests(JobCase):
    """Real UDP devices whose readings follow their damper and valve, or do not when `faults` says so."""

    BOXES = ("V1", "V2", "V3")

    def setUp(self):
        super().setUp()
        rows = [("Damper Cmd", "AO-1", "%"), ("Damper Pos", "AI-1", "%"), ("Airflow", "AI-2", "cfm"), ("Airflow Setpoint", "AV-1", "cfm"), ("Reheat Valve", "AO-2", "%"), ("Discharge Temp", "AI-3", "degF")]
        self.slug = self.job(HEAD + "".join(f"{b},{70 + n},{name},{a},{u},,\n" for n, b in enumerate(self.BOXES) for name, a, u in rows))
        self.devs, self.fakes, self.faults, self.log = {}, {}, {b: set() for b in self.BOXES}, []
        for n, b in enumerate(self.BOXES):
            pts = [P(1, 1, "Damper Cmd", 40.0, writable=True), P(1, 2, "Reheat Valve", 0.0, writable=True), P(0, 1, "Pos", 40.0), P(0, 2, "Flow", 320.0), P(0, 3, "DAT", 55.0), P(2, 1, "Flow SP", 320.0)]
            self.devs[b] = dv.VirtualDevice(instance=70 + n, points={p.key: p for p in pts})
            self.fakes[b] = self.fake(self.devs[b], hook=lambda *_a, b=b: self.respond(b))
            self.go("controllers/bind", controller=b, ip="127.0.0.1", port=self.fakes[b].port)
        for target, name, value in ((vav_runner, "POLL_S", 0.01), (vav_runner, "SETTLE_S", 0.02), (vav_runner, "STEADY_S", 0.03)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = {**LIMITS, "stroke": 0.3, "minutes": 0.008, "track_minutes": 0.005}
        patch = mock.patch.object(job_api, "clean_vav_settings", side_effect=lambda raw, **_kw: {**self.settings, **raw})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.api.shutdown)

    def respond(self, b):
        p, bad = self.devs[b].points, self.faults[b]
        damper, valve = p[(1, 1)].resolve_value(), p[(1, 2)].resolve_value()
        if "stuck damper" in bad:
            damper = 40
        p[(0, 1)].value = float(damper)
        p[(0, 2)].value = 0.0 if "no fan" in bad else damper * 8.0
        heat = 100 if "leaking valve" in bad and getattr(self, "was_open", False) else 0 if "no heat" in bad else valve
        self.was_open = getattr(self, "was_open", False) or valve == 100
        p[(0, 3)].value = 55 + heat * 0.4
        if valve > 0 and p[(0, 2)].value <= 0:
            self.log.append(f"{b} heated without air")
        return False

    def go(self, path, **body):
        return self.post(f"/api/job/{path}", job=self.slug, **body)

    def start(self, *boxes, **settings):
        return self.go("vav/start", controllers=boxes or self.BOXES, settings=settings, initials="JN")

    def ended(self):
        end = time.monotonic() + 25
        while time.monotonic() < end:
            s = self.api.get("/api/job/vav/status", {})[0]
            if not s["running"]:
                return s
            time.sleep(0.02)
        self.fail(f"timed out: {s}")

    def results(self):
        return {(r["controller"], r["part"]): r for r in self.state(self.slug)["vav"]["rows"]}

    def assert_released(self):
        self.assertEqual(self.mgr.ledger.active(), [])
        for d in self.devs.values():
            self.assertEqual([d.points[k].resolve_value() for k in ((1, 1), (1, 2))], [40, 0])

    def test_good_boxes_pass_and_are_released(self):
        self.start()
        s = self.ended()
        self.assertEqual((s["finished"], s["total"], s["error"]), (3, 3, ""))
        got = self.results()
        self.assertEqual({r["status"] for r in got.values()}, {"pass"}, [r["last"] for r in got.values()])
        self.assertIn("Open: 100%, 800", got[("V1", "damper")]["last"]["seen"])
        self.assertIn("Open: 95", got[("V1", "reheat")]["last"]["seen"])
        self.assert_released()
        self.assertEqual((self.state(self.slug)["issues"], self.log), ([], []))
        self.assertEqual(self.state(self.slug)["summary"]["vav_done"], 6)
        self.assertIn("V3,Damper test,PASS", self.api.get("/api/job/vav.csv", {"job": [self.slug]})[0])

    def test_faults_are_found_reported_and_closed_by_a_pass(self):
        self.faults["V1"].add("stuck damper")
        self.faults["V2"].add("no heat")
        self.start()
        self.ended()
        got = self.results()
        self.assertEqual({k: r["status"] for k, r in got.items() if r["status"] != "pass"}, {("V1", "damper"): "fail", ("V2", "reheat"): "fail"})
        self.assertIn("commanded closed, but the position is 40%", got[("V1", "damper")]["last"]["detail"])
        self.assertIn("only went from 55 to 55", got[("V2", "reheat")]["last"]["detail"])
        state = self.state(self.slug)
        self.assertEqual([(i["controller"], i["status"]) for i in sorted(state["issues"], key=lambda i: i["controller"])], [("V1", "open"), ("V2", "open")])
        self.assertIn("2 VAV tests not passed", state["summary"]["outstanding"])
        self.assertIn("VAV damper and reheat valve tests", self.api.get("/api/job/report.html", {"job": [self.slug]})[0])
        self.assert_released()
        self.faults["V1"].clear()
        self.start("V1", reheat=False)
        self.ended()
        self.assertEqual([i["status"] for i in self.state(self.slug)["issues"] if i["controller"] == "V1"], ["closed"])

    def test_a_valve_that_does_not_close_fails(self):
        self.faults["V1"].add("leaking valve")
        self.start("V1", damper=False)
        self.ended()
        self.assertIn("still 95 after the valve closed", self.results()[("V1", "reheat")]["last"]["detail"])
        self.assertEqual(self.results()[("V1", "damper")]["status"], "untested")
        self.assert_released()

    def test_no_heat_without_airflow(self):
        self.faults["V1"].add("no fan")
        self.start("V1")
        self.ended()
        got = self.results()
        self.assertIn("no airflow", got[("V1", "damper")]["last"]["detail"])
        self.assertEqual((got[("V1", "reheat")]["status"], got[("V1", "reheat")]["last"]["detail"]), ("error", "no airflow, so the valve was not opened"))
        self.assertEqual(self.log, [])
        self.assert_released()

    def test_design_airflow_is_checked(self):
        self.go("balance/designs", text="V1,1000,200")
        self.start("V1", reheat=False)
        self.ended()
        self.assertIn("80% of design 1000", self.results()[("V1", "damper")]["last"]["detail"])

    def test_a_box_that_misses_its_airflow_setpoint_fails(self):
        self.devs["V1"].points[(2, 1)].value = 600.0
        self.start("V1", "V2", reheat=False)
        self.ended()
        got = self.results()
        self.assertEqual((got[("V1", "damper")]["status"], got[("V2", "damper")]["status"]), ("fail", "pass"))
        self.assertIn("in automatic the airflow is 320, but its setpoint is 600", got[("V1", "damper")]["last"]["detail"])
        self.assertIn("In automatic: 320 cfm, setpoint 320 cfm", got[("V2", "damper")]["last"]["seen"])
        self.assert_released()

    def test_only_a_few_boxes_run_at_once(self):
        most = []
        real = self.api.read_box

        def read(*args):
            most.append(sum(not b["done"] for b in self.api.vav.status()["boxes"].values()))
            return real(*args)

        with mock.patch.object(self.api, "read_box", side_effect=read):
            self.start(at_once=2, reheat=False)
            self.ended()
        self.assertEqual(max(most), 2)

    def test_stop_shutdown_and_release_all_release_every_box(self):
        self.settings["stroke"] = 60
        for b in self.BOXES:
            self.faults[b].add("stuck damper")
        for end in (lambda: self.go("vav/stop"), self.api.shutdown, self.mgr.release_overrides):
            self.start()
            until = time.monotonic() + 10
            while len(self.mgr.ledger.active()) < 6 and time.monotonic() < until:
                time.sleep(0.01)
            for path, body in (("group/start", {"point": "Airflow", "value": 1, "minutes": 1, "controllers": ["V1"]}),
                               ("snapshot/start", {"label": "x", "initials": "JN", "controllers": ["V1"]}), ("vav/start", {"controllers": ["V1"], "settings": {}, "initials": "JN"})):
                with self.assertRaisesRegex(ValueError, "wait for the"):
                    self.go(path, **body)
            end()
            self.ended()
            self.assert_released()
            self.assertEqual(self.results()[("V1", "damper")]["status"], "stopped")
        self.assertEqual(self.state(self.slug)["issues"], [])

    def test_an_existing_override_is_left_alone(self):
        self.devs["V1"].points[(1, 2)].priority_array[7] = 25.0
        self.start("V1", "V2")
        self.ended()
        got = self.results()
        self.assertIn("already overridden", got[("V1", "damper")]["last"]["detail"])
        self.assertEqual((got[("V1", "damper")]["status"], got[("V2", "damper")]["status"]), ("error", "pass"))
        self.assertEqual(self.devs["V1"].points[(1, 2)].priority_array[7], 25)

    def test_a_box_that_goes_quiet_does_not_stop_the_others(self):
        self.fakes["V1"].close()
        with mock.patch.object(self.api, "inspect_point", side_effect=self.quiet(self.api.inspect_point)):
            self.start("V1", "V2", reheat=False)
            self.ended()
        got = self.results()
        self.assertEqual((got[("V1", "damper")]["status"], got[("V2", "damper")]["status"]), ("error", "pass"))

    @staticmethod
    def quiet(real):
        def inspect(p, where):
            if p["controller"] == "V1":
                raise ValueError("no answer")
            return real(p, where)
        return inspect

    def test_a_failed_release_stops_the_batch(self):
        real = self.api.release_point
        with mock.patch.object(functest_runner.time, "sleep"), mock.patch.object(
                self.api, "release_point", side_effect=lambda p, w, **kw: (_ for _ in ()).throw(ValueError("busy")) if p["controller"] == "V1" else real(p, w, **kw)):
            self.start(at_once=1, reheat=False)
            s = self.ended()
        self.assertIn("V1 is still overridden", s["error"])
        self.assertEqual((s["finished"], s["boxes"]["V1"]["stuck"]), (1, True))
        self.assertIn("Still overridden", self.results()[("V1", "damper")]["last"]["detail"])
        self.assertEqual({e["obj_type"] for e in self.mgr.ledger.active()}, {1})  # its damper and valve

    def test_marking_by_hand(self):
        self.faults["V1"].add("stuck damper")
        self.start("V1", reheat=False)
        self.ended()
        mark = {"controller": "V1", "part": "damper", "outcome": "pass", "note": "linkage fixed, watched it stroke", "initials": "JN"}
        for bad in ({"note": " "}, {"initials": ""}, {"outcome": "retest"}, {"part": "fan"}, {"controller": "V9"}):
            with self.assertRaises(ValueError):
                self.go("vav/mark", **{**mark, **bad})
        self.go("vav/mark", **mark)
        self.go("vav/mark", **{**mark, "part": "reheat", "outcome": "na", "note": "cooling only"})
        got = self.results()
        self.assertEqual((got[("V1", "damper")]["status"], got[("V1", "reheat")]["status"]), ("pass", "na"))
        state = self.state(self.slug)
        self.assertEqual((state["issues"][0]["status"], state["summary"]["vav_done"]), ("closed", 2))
        self.assertIn("Marked by hand: linkage fixed", self.api.get("/api/job/report.html", {"job": [self.slug]})[0])
        self.start("V1", reheat=False)  # an automatic result takes over again
        self.ended()
        self.assertEqual(self.results()[("V1", "damper")]["status"], "fail")

    def test_bad_requests(self):
        for boxes, settings in (((), {}), (("V9",), {}), (("V1",), {"damper": False, "reheat": False})):
            with self.assertRaises(ValueError):
                self.go("vav/start", controllers=boxes, settings=settings, initials="JN")
        with self.assertRaisesRegex(ValueError, "initials"):
            self.go("vav/start", controllers=["V1"], settings={}, initials="")
        self.mgr.read_only = True
        with self.assertRaises(PermissionError):
            self.start()


if __name__ == "__main__":
    unittest.main()
