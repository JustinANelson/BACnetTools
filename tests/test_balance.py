"""VAV air balancing and group commands."""

import time
import unittest
from unittest import mock

from bacnet_tools import balance, boxes, group_runner, job_api
from bacnet_tools import device as dv
from tests.test_job_checkout import HEAD, JobCase

P = dv.BacnetPoint


class BalanceRuleTests(unittest.TestCase):
    def test_setup_and_designs_are_checked(self):
        s = balance.clean_setup({})
        self.assertEqual((s["tolerance"], s["formula"], s["flow"]), (10, "gain", ""))
        for bad in ({"tolerance": 0}, {"tolerance": 51}, {"tolerance": "x"}, {"formula": "magic"}):
            with self.assertRaises(ValueError):
                balance.clean_setup(bad)
        self.assertEqual(balance.clean_design({"max": "1,200", "min": 0}), {"max": 1200, "min": None, "heat": None})
        for bad in ({"max": -1}, {"max": 100, "min": 200}, {"max": "lots"}):
            with self.assertRaises(ValueError):
                balance.clean_design(bad)

    def test_pasted_designs(self):
        got = balance.parse_designs("Box\tMax\tMin\nvav-1\t800\t200\t400\nVAV-2\t650\n", ["VAV-1", "VAV-2"])
        self.assertEqual(got, {"VAV-1": {"max": 800, "min": 200, "heat": 400}, "VAV-2": {"max": 650, "min": None, "heat": None}})
        with self.assertRaisesRegex(ValueError, "line 1: VAV-9 is not in the points list; line 2"):
            balance.parse_designs("VAV-9,1\nVAV-1,100,200", ["VAV-1"])
        with self.assertRaises(ValueError):
            balance.parse_designs("", ["VAV-1"])

    def test_judging_against_design_and_the_controller(self):
        self.assertEqual(balance.judge(800, 720, 725, 10), {"percent": 90.0, "outcome": "pass", "detail": ""})
        self.assertIn("89% of design", balance.judge(800, 712, 712, 10)["detail"])
        self.assertIn("controller reads 600", balance.judge(800, 800, 600, 10)["detail"])
        self.assertEqual(balance.judge(800, 800, None, 10)["outcome"], "pass")
        self.assertEqual(balance.judge(800, 0, 0, 10)["outcome"], "fail")

    def test_factor_correction_makes_the_reading_match(self):
        # airflow = factor x signal
        k = balance.corrected_factor("gain", 1.5, 600, 720)
        self.assertAlmostEqual(k * (600 / 1.5), 720, places=0)
        # airflow = area x sqrt(pressure / factor)
        k = balance.corrected_factor("pressure", 2.0, 600, 720)
        flow = 600 * 2.0 ** 0.5 / k ** 0.5
        self.assertAlmostEqual(flow, 720, delta=0.5)
        for args in ((None, 600, 700), (1, 0, 700), (1, None, 700), (1, 600, 0), (-1, 600, 700), (1, 700, 705)):
            self.assertIsNone(balance.corrected_factor("gain", *args))

    def test_airflows_are_shown_without_noise(self):
        self.assertEqual([balance.show_flow(v) for v in (799.8045, 12345.67, 0.35214, None)], [799.8, 12345.7, 0.3521, None])

    def test_changing_the_design_means_measuring_again(self):
        designs = {"A": {"max": 800, "min": 200, "heat": None}}
        first = {"controller": "A", "target": "max", "design": 800, "outcome": "fail", "measured": 600}
        last = {**first, "outcome": "pass", "measured": 790}
        rows = balance.flow_rows(["A", "B"], designs, [first, last])
        self.assertEqual([(r["target"], r["status"], r["times"]) for r in rows], [("max", "pass", 2), ("min", "untested", 0)])
        self.assertEqual(rows[0]["first"]["measured"], 600)
        designs["A"]["max"] = 900
        self.assertEqual(balance.flow_rows(["A"], designs, [first, last])[0]["status"], "retest")

    def test_group_commands_are_checked(self):
        good = {"point": "Damper", "value": "100", "minutes": 5}
        self.assertEqual(balance.clean_hold(good), {"point": "Damper", "value": 100, "minutes": 5})
        for bad in ({"point": ""}, {"value": ""}, {"minutes": 0}, {"minutes": 481}, {"value": "open"}):
            with self.assertRaises(ValueError):
                balance.clean_hold({**good, **bad})


class BalancingCase(JobCase):
    def setUp(self):
        super().setUp()
        rows = "".join(f"{n},{i},Flow,AI-1,cfm,,\n{n},{i},Flow SP,AV-1,cfm,0-1000,\n{n},{i},{n} K,AV-2,,,\n" for n, i in (("V1", 77), ("V2", 78)))
        self.slug = self.job(HEAD + rows)
        self.devs, self.fakes = {}, {}
        for n, i in (("V1", 77), ("V2", 78)):
            pts = [P(0, 1, "Flow", 600.0, units=84), P(2, 1, "Flow SP", 300.0, units=84, writable=True), P(2, 2, f"{n} K", 1.5, writable=True)]
            self.devs[n] = dv.VirtualDevice(instance=i, points={p.key: p for p in pts})
            self.fakes[n] = self.fake(self.devs[n])
            self.go("controllers/bind", controller=n, ip="127.0.0.1", port=self.fakes[n].port)
        retry = mock.patch.object(group_runner, "RETRY_S", 0.01)
        retry.start()
        self.addCleanup(retry.stop)
        self.addCleanup(self.api.shutdown)

    def go(self, path, **body):
        return self.post(f"/api/job/{path}", job=self.slug, **body)

    def setpoint(self, name):
        return self.devs[name].points[(2, 1)].resolve_value()


class BalancingTests(BalancingCase):
    def setUp(self):
        super().setUp()
        self.go("balance/setup", setup={"flow": "Flow", "setpoint": "Flow SP", "factor": "{controller} K"})
        self.go("balance/designs", text="V1, 800, 200")

    def record(self, measured, reading=600, target="max", design=800, **kw):
        return self.go("balance/record", controller="V1", target=target, design=design, measured=measured, reading=reading,
                       factor=1.5, initials="JN", **kw)["result"]

    def test_reading_a_box(self):
        got = self.go("balance/read", controller="V1")
        self.assertEqual(got["problems"], [])
        self.assertEqual({r: p["value"] for r, p in got["points"].items()}, {"flow": 600, "setpoint": 300, "factor": 1.5})
        self.go("balance/setup", setup={"flow": "Nope", "setpoint": "Flow"})
        got = self.go("balance/read", controller="V1")
        self.assertEqual((got["points"], len(got["problems"])), ({}, 2))

    def test_results_suggest_a_factor_and_drive_issues(self):
        r = self.record(720)
        self.assertEqual((r["outcome"], r["percent"], r["new_factor"]), ("fail", 90.0, 1.8))
        s = self.state(self.slug)
        self.assertEqual([(i["key"], i["status"]) for i in s["issues"]], [("balance:max:V1", "open")])
        self.assertIn("1 airflow outside the tolerance", s["summary"]["outstanding"])
        self.assertIn("1 airflow not measured", s["summary"]["outstanding"])
        self.record(790, 795, note="<i>ok</i>")
        s = self.state(self.slug)
        self.assertEqual((s["issues"][0]["status"], s["summary"]["flows_done"]), ("closed", 1))
        get = lambda path: self.api.get(f"/api/job/{path}", {"job": [self.slug]})[0]  # noqa: E731
        self.assertIn("V1,Cooling maximum,800,PASS,720,790", get("balance.csv"))
        report = get("report.html")
        self.assertIn("Air balancing", report)
        self.assertIn("&lt;i&gt;ok", report)
        self.assertNotIn("<i>ok", report)

    def test_records_are_checked(self):
        for kw in ({"measured": ""}, {"measured": -5}, {"measured": 1, "target": "heat", "design": None}, {"measured": 1, "target": "x"}):
            with self.assertRaises(ValueError):
                self.record(**kw)
        self.go("balance/designs", controller="V1", design={"max": 900})
        with self.assertRaisesRegex(ValueError, "was changed"):
            self.record(790)
        with self.assertRaises(ValueError):
            self.go("balance/designs", controller="V9", design={"max": 900})

    def test_signoff_notices_later_measurements(self):
        self.go("signoff", name="Pat", confirm=True)
        self.record(790, 790)
        self.assertFalse(self.state(self.slug)["signoffs"][0]["current"])


class BoxColumnTests(unittest.TestCase):
    def points(self, *rows):
        return [{"controller": c, "name": n, "obj_type": t, "instance": i} for i, (c, n, t) in enumerate(rows)]

    def test_columns_are_guessed_from_common_names(self):
        names = [("VAV-1 Damper Command", "AO"), ("VAV-1 Damper Position", "AI"), ("Airflow", "AI"), ("Airflow Setpoint", "AV"), ("ReheatValve", "AO"),
                 ("Perimeter_Heating_Valve", "AO"), ("Discharge Air Temp", "AI"), ("Zone Temp", "AI"), ("Zone Temp Setpoint", "AV"), ("Damper Min", "AV")]
        self.assertEqual(boxes.guess_columns(self.points(*(("VAV-1", n, t) for n, t in names))), {
            "damper": "{controller} Damper Command", "position": "{controller} Damper Position", "flow": "Airflow", "reheat": "ReheatValve",
            "perimeter": "Perimeter_Heating_Valve", "discharge": "Discharge Air Temp", "room": "Zone Temp"})
        self.assertEqual(set(boxes.guess_columns(self.points(("A", "Fan", "BO"), ("A", "DMPR-POS", "AI"))).items()) - {("position", "DMPR-POS")},
                         {(r, "") for r in boxes.COLUMNS if r != "position"})

    def test_rows_leave_out_what_a_box_does_not_have(self):
        points = self.points(("V1", "V1 Dmpr", "AO"), ("V1", "Flow", "AI"), ("V2", "Flow", "AI"), ("V3", "V3 Dmpr", "AI"), ("V4", "Other", "AI"))
        rows = boxes.box_rows(boxes.clean_columns({"damper": "{controller} dmpr", "flow": "Flow"}), points)
        self.assertEqual([(r["name"], sorted(r["points"])) for r in rows], [("V1", ["damper", "flow"]), ("V2", ["flow"])])  # V3's cannot be commanded


class GroupCommandTests(BalancingCase):
    def start(self, **kw):
        return self.go("group/start", **{"point": "Flow SP", "value": 700, "minutes": 5, "controllers": ["V1", "V2"], **kw})

    def status(self):
        return self.api.get("/api/job/group/status", {})[0]

    def wait(self, check):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            s = self.status()
            if check(s):
                return s
            time.sleep(0.01)
        self.fail(f"timed out: {s}")

    def ended(self):
        return self.wait(lambda s: not s["running"])

    def held(self, **want):
        """Wait until exactly these controllers are held at these values."""
        return self.wait(lambda s: not s["busy"] and {i["controller"]: i["value"] for i in s["items"]} == want)

    def factor(self, name):
        return self.devs[name].points[(2, 2)].resolve_value()

    def test_holds_every_box_then_releases_them(self):
        self.start()
        s = self.held(V1=700, V2=700)
        self.assertEqual((self.setpoint("V1"), self.setpoint("V2"), s["problems"]), (700, 700, []))
        self.assertGreater(s["items"][0]["left"], 200)
        for path, body in (("snapshot/start", {"label": "x"}), ("test/start", {"test": 1, "text": []})):
            with self.assertRaisesRegex(ValueError, "group command"):
                self.go(path, initials="JN", controllers=["V1"], **body)
        other = self.post("/api/jobs/create", name="Other")["job"]
        with self.assertRaisesRegex(ValueError, "another job"):
            self.api.group.command(other, {}, [])
        self.go("group/stop")
        self.assertEqual(self.ended()["problems"], [])
        self.assertEqual((self.setpoint("V1"), self.setpoint("V2"), self.mgr.ledger.active()), (300, 300, []))

    def test_changing_a_value_does_not_release_in_between(self):
        self.start()
        self.held(V1=700, V2=700)
        sent = []
        real = job_api.write_property
        with mock.patch.object(job_api, "write_property", side_effect=lambda *a, **kw: sent.append(kw["value_type"]) or real(*a, **kw)):
            self.start(value=400, controllers=["V1"])
            self.held(V1=400, V2=700)
        self.assertEqual((sent, self.setpoint("V1"), self.setpoint("V2")), (["real"], 400, 700))
        self.go("group/release", point="Flow SP", controllers=["V2"])
        self.held(V1=400)
        self.assertEqual((self.setpoint("V1"), self.setpoint("V2")), (400, 300))

    def test_several_points_are_held_together(self):
        self.start()
        self.start(point="{controller} K", value=2, controllers=["V1"])
        self.wait(lambda s: len(s["items"]) == 3 and not s["busy"])
        self.assertEqual((self.setpoint("V1"), self.factor("V1"), self.factor("V2")), (700, 2, 1.5))
        self.go("group/release", point="Flow SP", controllers=["V1", "V2"])
        self.wait(lambda s: len(s["items"]) == 1 and not s["busy"])
        self.assertEqual((self.setpoint("V1"), self.factor("V1")), (300, 2))
        self.go("group/release", controllers=["V1"])
        self.ended()
        self.assertEqual(self.factor("V1"), 1.5)

    def test_each_command_is_released_when_its_time_is_up(self):
        self.start(point="{controller} K", value=2, controllers=["V2"])
        with mock.patch.object(job_api, "clean_hold", return_value={"point": "Flow SP", "value": 700, "minutes": 0.002}):
            self.start()
        self.wait(lambda s: [i["point"] for i in s["items"]] == ["{controller} K"] and not s["busy"] and self.setpoint("V1") == 300)
        self.assertEqual((self.setpoint("V2"), self.factor("V2")), (300, 2))

    def test_existing_overrides_are_left_alone(self):
        self.devs["V1"].points[(2, 1)].priority_array[7] = 555.0
        self.start()
        s = self.held(V2=700)
        self.assertEqual([p["controller"] for p in s["problems"]], ["V1"])
        self.go("group/stop")
        self.ended()
        self.assertEqual((self.setpoint("V1"), self.setpoint("V2")), (555, 300))

    def test_a_command_whose_reply_is_lost_is_still_released(self):
        real = job_api.write_property

        def lose_reply(*args, **kw):
            real(*args, **kw)
            if kw.get("value_type") != "null":
                raise TimeoutError("no reply")
            return {"ok": True}

        with mock.patch.object(job_api, "write_property", side_effect=lose_reply):
            self.start(controllers=["V1"])
            self.held(V1=700)
            self.assertEqual(self.setpoint("V1"), 700)
            self.go("group/stop")
            self.ended()
        self.assertEqual((self.setpoint("V1"), self.mgr.ledger.active()), (300, []))

    def test_a_failed_release_is_reported_and_stays_in_the_ledger(self):
        self.start(controllers=["V1"])
        self.held(V1=700)
        with mock.patch.object(job_api, "write_property", return_value={"ok": False, "error": "busy"}):
            self.go("group/stop")
            self.assertEqual([(p["controller"], p["stuck"]) for p in self.ended()["problems"]], [("V1", True)])
        self.assertEqual(len(self.mgr.ledger.active()), 1)

    def test_a_point_released_elsewhere_is_no_longer_held(self):
        self.start()
        self.held(V1=700, V2=700)
        p = next(p for p in self.state(self.slug)["points"] if p["controller"] == "V1" and p["name"] == "Flow SP")
        self.go("point/release", point=p["id"], address=p["address"])
        self.held(V2=700)

    def test_closing_the_program_and_release_all_end_it(self):
        for end in (self.api.shutdown, self.mgr.release_overrides):
            self.start()
            self.held(V1=700, V2=700)
            end()
            self.assertEqual((self.status()["running"], self.setpoint("V1"), self.setpoint("V2")), (False, 300, 300))

    def test_bad_requests(self):
        for kw in ({"controllers": []}, {"controllers": ["V9"]}, {"point": "Flow"}, {"point": "Nope"}):
            with self.assertRaises(ValueError):
                self.start(**kw)
        self.start(value=5000)  # outside the list's range, so no box is commanded
        s = self.ended()
        self.assertEqual((s["items"], len(s["problems"]), self.setpoint("V1")), ([], 2, 300))
        self.mgr.read_only = True
        with self.assertRaises(PermissionError):
            self.start()

    def test_reading_many_boxes(self):
        self.go("group/columns", columns={"flow": "Flow", "damper": "Flow SP", "room": "Nope"})
        table = self.state(self.slug)["boxes"]
        self.assertEqual([(r["name"], sorted(r["points"])) for r in table["rows"]], [("V1", ["damper", "flow"]), ("V2", ["damper", "flow"])])
        self.fakes["V2"].close()
        with mock.patch.object(job_api, "read_property_multiple", side_effect=lambda *a, **kw: real(*a, **{**kw, "timeout": 0.2})):
            got = self.go("group/read", controllers=["V1", "V2", "V9"])["boxes"]
        self.assertEqual(got, {"V1": {"values": {"flow": {"value": 600, "fault": False}, "damper": {"value": 300, "fault": False}}},
                               "V2": {"error": "did not answer"}})
        # A controller without ReadPropertyMultiple is read one point at a time
        with mock.patch.object(job_api, "read_property_multiple", return_value={"ok": False, "pdu": "Reject"}):
            self.assertEqual(self.go("group/read", controllers=["V1"])["boxes"]["V1"]["values"]["flow"]["value"], 600)


real = job_api.read_property_multiple


if __name__ == "__main__":
    unittest.main()
