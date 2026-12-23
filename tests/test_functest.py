"""Functional tests: step rules, running against a device, and always giving control back."""

import csv
import json
import sqlite3
import time
import unittest
from unittest import mock

from bacnet_tools import device as dv
from bacnet_tools import functest as ft
from bacnet_tools import functest_runner, job_api, job_store
from bacnet_tools import pointlist as pl
from bacnet_tools.web import make_server
from tests.test_job_checkout import HEAD, JobCase


def cmd(point, value):
    return {"action": "set", "point": point, "value": value}


def check(point, op, value, **kw):
    return {"action": "check", "point": point, "op": op, "value": value, **kw}


def ask(question="Did it move?"):
    return {"action": "ask", "question": question}


def rec(point):
    return {"action": "record", "point": point}


class StepTests(unittest.TestCase):
    def test_only_used_fields_are_kept(self):
        t = ft.clean_test({"name": " A  b ", "steps": [
            {"action": "set", "point": " Damper ", "value": "50", "question": "x"},
            {"action": "check", "point": "Flow", "op": "between", "value": "1,000", "high": 1200, "within": ""},
        ]})
        self.assertEqual(t, {"name": "A b", "purpose": "", "keep_going": False, "steps": [
            {"action": "set", "point": "Damper", "value": 50},
            {"action": "check", "point": "Flow", "op": "between", "value": 1000, "high": 1200, "within": 0}]})

    def test_mistakes_name_the_step(self):
        for step, message in (
            ({"action": "jump"}, "step 1: choose what the step does"), (cmd("", 1), "choose a point"), (cmd("D", ""), "enter a value"),
            (cmd("D", "nan"), "enter a value"), ({"action": "wait", "seconds": 0}, "seconds"), ({"action": "wait", "seconds": 9999}, "3600"),
            (check("F", "between", 5, high=1), "above the high end"), (check("F", "between", 5), "both ends"),
            (check("F", "near", 5), "choose what to check"), (check("F", "rises", 5), "records F"), (ask(""), "enter a question"),
        ):
            with self.assertRaisesRegex(ValueError, message):
                ft.clean_test({"name": "T", "steps": [step]})
        for bad in ({"name": "", "steps": [ask()]}, {"name": "T", "steps": []}, {"name": "T", "steps": [cmd("D", 1)]}):
            with self.assertRaises(ValueError):
                ft.clean_test(bad)

    def test_evaluate(self):
        for step, value, base, ok in (
            (check("F", "between", 10, high=20), 20, None, True), (check("F", "between", 10, high=20), 20.1, None, False),
            (check("F", "at_least", 72.4), 72.4000015, None, True), (check("F", "at_most", 72.4), 72.5, None, False),
            (check("F", "equals", 1), True, None, True), (check("F", "equals", 1), 0, None, False),
            (check("F", "rises", 5), 15, 10, True), (check("F", "rises", 5), 5, 10, False), (check("F", "falls", 5), 5, 10, True),
            (check("F", "falls", 5), 9, 10, False), (check("F", "rises", 5), 15, None, False),
            (check("F", "at_least", 0), "72", None, False), (check("F", "at_least", 0), float("nan"), None, False),
        ):
            self.assertIs(ft.evaluate(step, value, base)[0], ok, (step, value))

    def test_points_are_found_by_name_on_each_controller(self):
        test = ft.clean_test({"name": "T", "steps": [cmd("{controller} Damper", 1), check("Flow", "at_least", 1), {"action": "release", "point": "Temp"}]})
        points = [{"name": "vav-2 damper", "obj_type": "AO", "instance": 1}, {"name": "Flow", "obj_type": None, "instance": None},
                  {"name": "Temp", "obj_type": "AI", "instance": 1}]
        found, problems = ft.resolve(test, "VAV-2", points)
        self.assertEqual(list(found), ["{controller} Damper"])
        self.assertEqual(problems, ["Flow has no BACnet address", "Temp is AI-1, which cannot be commanded"])
        self.assertEqual(ft.resolve(test, "VAV-3", points)[1][0], "no point named VAV-3 Damper")

    def test_starters_are_valid_and_fit_the_blank_template(self):
        rows = pl.parse_table(pl.template_csv())
        cols = pl.guess_columns(rows)
        points = pl.read_points(rows, cols["header_row"], cols["mapping"])["points"]
        for t in ft.starter_tests():
            clean = ft.clean_test(t)
            self.assertEqual(clean["steps"], t["steps"])
            self.assertEqual(ft.resolve(clean, "VAV-1", points)[1], [])


class RunTests(JobCase):
    TEXT = HEAD + ("V1,77,Zone_Temp,AI-1,degF,0-100,1\nV1,77,Damper_Cmd,AO-1,%,0-100,\n"
                   "V1,77,Fan_Cmd,BO-1,,,\nV2,78,Zone_Temp,AI-1,degF,0-100,1\nV2,78,Damper_Cmd,AO-1,%,0-100,\n")
    AO = (dv.OBJ_ANALOG_OUTPUT, 1)

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(functest_runner, "POLL_S", 0.02)
        patch.start()
        self.addCleanup(patch.stop)
        self.slug = self.job(self.TEXT)
        self.devs = {}
        for name, inst in (("V1", 77), ("V2", 78)):
            self.devs[name] = dv.VirtualDevice(instance=inst)
            port = self.fake(self.devs[name]).port
            self.post("/api/job/controllers/bind", job=self.slug, controller=name, ip="127.0.0.1", port=port)
        self.addCleanup(self.mgr.jobs.close)

    def save(self, *steps, **kw):
        return self.post("/api/job/test/save", job=self.slug, test={"name": kw.pop("name", "T"), "steps": list(steps), **kw})["id"]

    def row_of(self, test_id):
        return next(t for t in self.state(self.slug)["tests"] if t["id"] == test_id)

    def start(self, test_id, *controllers, **kw):
        return self.post("/api/job/test/start", **{
            "job": self.slug, "test": test_id, "text": self.row_of(test_id)["text"],
            "controllers": list(controllers or ("V1",)), "initials": "JN", **kw})

    def status(self):
        return self.api.get("/api/job/test/status", {})[0]

    def until(self, ready, seconds=5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            s = self.status()
            if ready(s):
                return s
            time.sleep(0.01)
        self.fail(f"timed out: {s}")

    def finish(self):
        return self.until(lambda s: not s["running"], 10)["finished"]

    def runs(self):
        return job_store.Job(self.slug).load()["runs"]

    def slots(self, name="V1", key=AO):
        return self.devs[name].points[key].priority_array

    def test_pass_releases_everything_and_is_recorded(self):
        tid = self.save(cmd("Damper_Cmd", 80), check("Damper_Cmd", "equals", 80), cmd("Fan_Cmd", 0), check("Zone_Temp", "between", 70, high=75))
        self.start(tid)
        self.assertEqual([f["outcome"] for f in self.finish()], ["pass"])
        self.assertEqual((self.slots()[7], self.slots(key=(dv.OBJ_BINARY_OUTPUT, 1))[7], self.mgr.ledger.active()), (None, None, []))
        self.assertEqual(len(self.mgr.ledger.all_entries()), 2)
        run = self.runs()[0]
        self.assertEqual((run["controller"], run["initials"], run["unreleased"]), ("V1", "JN", []))
        self.assertEqual([s["outcome"] for s in run["steps"]], ["pass"] * 4)
        self.assertEqual(run["steps"][3]["detail"], "read 72.5")

    def test_failed_check_stops_or_carries_on(self):
        steps = (cmd("Damper_Cmd", 80), check("Zone_Temp", "at_least", 90), check("Zone_Temp", "at_least", 70))
        self.start(self.save(*steps))
        self.finish()
        self.start(self.save(*steps, name="T2", keep_going=True))
        self.finish()
        self.assertEqual([[s["outcome"] for s in r["steps"]] for r in self.runs()], [["pass", "fail"], ["pass", "fail", "pass"]])
        self.assertEqual([r["outcome"] for r in self.runs()], ["fail", "fail"])
        self.assertEqual(self.slots()[7], None)

    def test_check_waits_for_the_value(self):
        self.start(self.save(rec("Zone_Temp"), check("Zone_Temp", "rises", 5, within=5)))
        self.until(lambda s: s["current"] == 1)
        self.devs["V1"].points[(dv.OBJ_ANALOG_INPUT, 1)].value = 80.0
        self.assertEqual(self.finish()[0]["outcome"], "pass")
        self.assertIn("rose by 7.5", self.runs()[0]["steps"][1]["detail"])

    def test_stop_releases_and_ends_the_queue(self):
        self.start(self.save(cmd("Damper_Cmd", 80), {"action": "wait", "seconds": 600}, ask()), "V1", "V2")
        self.until(lambda s: s["current"] == 1 and s["left"])
        self.assertEqual(self.slots()[7], 80)
        with self.assertRaisesRegex(ValueError, "already running"):
            self.start(self.row_of(1)["id"])
        self.post("/api/job/test/stop")
        self.assertEqual([(f["controller"], f["outcome"]) for f in self.finish()], [("V1", "stopped")])
        self.assertEqual((self.slots()[7], self.mgr.ledger.active()), (None, []))

    def test_questions(self):
        tid = self.save(cmd("Damper_Cmd", 80), ask())
        for ok, outcome in ((True, "pass"), (False, "fail")):
            self.start(tid)
            q = self.until(lambda s: s.get("ask"))["ask"]
            self.assertEqual(q["question"], "Did it move?")
            with self.assertRaisesRegex(ValueError, "no longer waiting"):
                self.post("/api/job/test/answer", ask=q["id"] + 1, ok=True)
            self.post("/api/job/test/answer", ask=q["id"], ok=ok, note="linkage loose")
            self.assertEqual(self.finish()[0]["outcome"], outcome)
        self.assertEqual(self.runs()[1]["steps"][1]["detail"], "linkage loose")
        self.start(tid)
        with mock.patch.object(functest_runner, "ASK_LIMIT_S", 0):
            self.assertEqual(self.finish()[0]["outcome"], "error")
        self.assertEqual(self.slots()[7], None)

    def test_queue_runs_each_controller(self):
        self.start(self.save(cmd("Damper_Cmd", 80), check("Zone_Temp", "at_least", 70)), "V1", "V2")
        self.assertEqual([(f["controller"], f["outcome"]) for f in self.finish()], [("V1", "pass"), ("V2", "pass")])
        self.assertEqual((self.slots()[7], self.slots("V2")[7]), (None, None))

    def test_an_existing_override_is_left_alone(self):
        self.slots()[7] = 33.0
        self.start(self.save(cmd("Fan_Cmd", 0), cmd("Damper_Cmd", 80), ask()))
        f = self.finish()[0]
        self.assertEqual((f["outcome"], self.slots()[7], self.mgr.ledger.all_entries()), ("error", 33.0, []))
        self.assertIn("already overridden", f["detail"])

    def test_command_that_has_no_effect_is_an_error(self):
        self.slots()[4] = 10.0
        self.start(self.save(cmd("Damper_Cmd", 80), ask()))
        self.assertIn("priority 5", self.finish()[0]["detail"])
        self.assertEqual((self.slots()[7], self.slots()[4]), (None, 10.0))

    def test_out_of_range_command_is_an_error(self):
        self.start(self.save(cmd("Damper_Cmd", 150), ask()))
        self.assertIn("outside the range", self.finish()[0]["detail"])

    def test_out_of_service_reading_proves_nothing(self):
        self.devs["V1"].points[(dv.OBJ_ANALOG_INPUT, 1)].out_of_service = True
        self.start(self.save(check("Zone_Temp", "at_least", 0)))
        self.assertIn("out of service", self.finish()[0]["detail"])

    def test_unanswered_command_is_still_released(self):
        real = job_api.write_property

        def lose_reply(*a, **kw):
            real(*a, **kw)
            if kw["value_type"] != "null":
                raise TimeoutError("no reply")
            return {"ok": True}

        with mock.patch.object(job_api, "write_property", side_effect=lose_reply):
            self.start(self.save(cmd("Damper_Cmd", 80), ask()))
            self.assertEqual(self.finish()[0]["outcome"], "error")
        self.assertEqual((self.slots()[7], self.mgr.ledger.active()), (None, []))

    def test_failed_release_is_reported_and_ends_the_queue(self):
        real = job_api.write_property

        def no_release(*a, **kw):
            return {"ok": False, "error": "busy"} if kw["value_type"] == "null" else real(*a, **kw)

        with mock.patch.object(job_api, "write_property", side_effect=no_release):
            self.start(self.save(cmd("Damper_Cmd", 80), check("Zone_Temp", "at_least", 0)), "V1", "V2")
            f = self.finish()
        self.assertEqual([(x["controller"], x["outcome"], x["unreleased"]) for x in f], [("V1", "error", ["Damper_Cmd (AO-1)"])])
        self.assertEqual(len(self.mgr.ledger.active()), 1)  # Release All still covers it

    def test_release_all_and_closing_the_server_stop_the_test(self):
        tid = self.save(cmd("Damper_Cmd", 80), {"action": "wait", "seconds": 600}, ask())
        self.start(tid)
        self.until(lambda s: s["current"] == 1)
        self.assertTrue(self.mgr.release_overrides()["ok"])
        self.assertEqual((self.status()["running"], self.slots()[7]), (False, None))
        srv = make_server(self.mgr, "127.0.0.1", 0)
        self.start(tid)
        self.until(lambda s: s["current"] == 1)
        srv.server_close()
        self.assertEqual((self.status()["running"], self.slots()[7]), (False, None))

    def test_refused_starts(self):
        tid = self.save(cmd("Damper_Cmd", 80), cmd("Fan_Cmd", 1), ask())
        for kw, message in (({"initials": " "}, "initials"), ({"text": ["old"]}, "another window"), ({"controllers": []}, "at least one"),
                            ({"controllers": ["V2"]}, "V2: no point named Fan_Cmd"), ({"controllers": ["V9"]}, "not in the points list"), ({"test": 99}, "no longer")):
            with self.assertRaisesRegex(ValueError, message):
                self.start(tid, **kw)
        self.mgr.read_only = True
        with self.assertRaises(PermissionError):
            self.start(tid)
        self.start(self.save(check("Zone_Temp", "at_least", 0), name="Read only"))
        self.assertEqual(self.finish()[0]["outcome"], "pass")

    def test_changes_need_a_new_run(self):
        steps = [check("Zone_Temp", "at_least", 70)]
        tid = self.save(*steps)

        def status():
            return self.row_of(tid)["controllers"][0]["status"]
        self.assertEqual(status(), "untested")
        self.start(tid)
        self.finish()
        self.assertEqual(status(), "pass")
        self.post("/api/job/test/save", job=self.slug, id=tid, test={"name": "Renamed", "steps": steps})
        self.assertEqual(status(), "pass")
        self.post("/api/job/test/save", job=self.slug, id=tid, test={"name": "Renamed", "steps": [check("Zone_Temp", "at_least", 71)]})
        self.assertEqual(status(), "retest")
        self.post("/api/job/test/save", job=self.slug, id=tid, test={"name": "Renamed", "steps": steps})
        self.load(self.slug, self.TEXT.replace("V1,77,Zone_Temp,AI-1", "V1,77,Zone_Temp,AI-9"))
        self.assertEqual(status(), "retest")

    def test_marking_by_hand(self):
        tid = self.save(check("No such point", "at_least", 1))  # it cannot be run, but it can still be marked
        mark = {"job": self.slug, "test": tid, "text": self.row_of(tid)["text"], "controller": "V1", "outcome": "fail",
                "note": "smoke damper shut", "initials": "JN"}
        for bad in ({"note": ""}, {"initials": ""}, {"outcome": "stopped"}, {"controller": "V9"}, {"text": ["other"]}):
            with self.assertRaises(ValueError):
                self.post("/api/job/test/mark", **{**mark, **bad})
        self.post("/api/job/test/mark", **mark)
        self.assertEqual([i["status"] for i in self.state(self.slug)["issues"]], ["open"])
        self.post("/api/job/test/mark", **{**mark, "outcome": "pass", "note": "watched it work"})
        row = self.row_of(tid)["controllers"][0]
        self.assertEqual((row["status"], row["last"]["manual"], row["last"]["detail"]), ("pass", True, "Marked by hand: watched it work"))
        self.assertEqual([i["status"] for i in self.state(self.slug)["issues"]], ["closed"])
        self.assertIn("Checked by the tech", self.api.get("/api/job/runs.csv", {"job": [self.slug]})[0])

    def test_manage_and_copy_between_jobs(self):
        tid = self.save(ask())
        with self.assertRaisesRegex(ValueError, "already a test"):
            self.save(ask(), name="t")
        other = self.post("/api/jobs/create", name="Other")["job"]
        self.assertEqual(self.post("/api/job/test/copy", job=other, source=self.slug)["copied"], ["T"])
        self.assertEqual(self.post("/api/job/test/copy", job=other, source=self.slug), {"ok": True, "copied": [], "skipped": ["T"]})
        self.start(tid)
        self.post("/api/job/test/answer", ask=self.until(lambda s: s.get("ask"))["ask"]["id"], ok=True)
        self.finish()
        self.post("/api/job/test/remove", job=self.slug, id=tid)
        self.assertEqual((self.state(self.slug)["tests"], len(self.runs())), ([], 1))

    def test_downloads(self):
        self.start(self.save(check("Zone_Temp", "at_least", 90)), "V1")
        self.finish()

        def rows(name):
            return list(csv.reader(self.api.get(f"/api/job/{name}.csv", {"job": [self.slug]})[0].lstrip("\ufeff").splitlines()))
        self.assertEqual([r[1:3] for r in rows("tests")[1:]], [["V1", "FAIL"], ["V2", "UNTESTED"]])
        self.assertEqual(rows("runs")[1][8:], ["FAIL", "read 72.5"])
        self.assertEqual(self.api.get("/api/job/test/run", {"job": [self.slug], "run": ["1"]})[0]["run"]["outcome"], "fail")

    def test_job_file_from_v05_still_opens(self):
        path = job_store.Job(self.slug).path
        db = sqlite3.connect(path)
        db.executescript("DROP TABLE tests; DROP TABLE runs;")
        db.close()
        self.assertEqual(self.state(self.slug)["tests"], [])
        self.save(ask())
        self.assertEqual(json.loads(json.dumps(self.state(self.slug)["tests"]))[0]["name"], "T")


if __name__ == "__main__":
    unittest.main()
