"""Issues, snapshots, trends and the commissioning report."""

import json
import sqlite3
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from bacnet_tools import cxreport, functest_runner, issues, job_store, snapshot, trend
from bacnet_tools import device as dv
from bacnet_tools.web import make_server
from tests.test_job_checkout import HEAD, JobCase


class IssueRuleTests(unittest.TestCase):
    def follow(self, issue, outcome, note=""):
        return issues.follow_outcome(issue, key="point:1", controller="V1", what="Damper", outcome=outcome, note=note, initials="JN", ts="T")

    def test_a_failure_opens_one_issue_and_a_pass_closes_it(self):
        self.assertIsNone(self.follow(None, "pass"))
        first = self.follow(None, "fail", "stuck")
        self.assertEqual((first["title"], first["status"]), ("Damper: stuck", "open"))
        fixed = issues.change_issue(first, {"status": "fixed", "note": "new actuator"}, "AB", "T2")
        again = self.follow(fixed, "fail", "still stuck")
        self.assertEqual((again["status"], again["title"]), ("open", "Damper: stuck"))
        closed = self.follow(again, "pass")
        self.assertEqual((closed["status"], len(closed["log"])), ("closed", 4))
        self.assertIsNone(self.follow(closed, "pass"))
        self.assertEqual(self.follow(closed, "fail", "leaks")["title"], "Damper: leaks")
        for outcome in ("stopped", "error"):  # says nothing about the equipment
            self.assertIsNone(self.follow(first, outcome))

    def test_changes_by_hand(self):
        one = issues.change_issue(None, {"title": " No  access ", "assigned": "Sparky"}, "JN", "T")
        self.assertEqual((one["title"], one["status"], len(one["log"])), ("No access", "open", 1))
        self.assertEqual(len(issues.change_issue(one, {"assigned": "TAB"}, "JN", "T")["log"]), 1)
        for given, who, message in (({"title": ""}, "JN", "what the issue is"), ({}, "", "initials"), ({"status": "gone"}, "JN", "choose"),
                                    ({"status": "closed"}, "JN", "note")):
            with self.assertRaisesRegex(ValueError, message):
                issues.change_issue(one, given, who, "T")
        self.assertIn("Ready to recheck", issues.issues_csv([{**one, "id": 1, "status": "fixed"}]))


class SnapshotRuleTests(unittest.TestCase):
    @staticmethod
    def snap(*points, **kw):
        keys = ("obj_type", "instance", "present_value", "active_priority")
        return {"complete": True, "warnings": [], "points": [
            {"type_name": f"t{p[0]}", "name": "", "relinquish_default": None, "out_of_service": False, **dict(zip(keys, p))} for p in points], **kw}

    def test_settings_are_told_apart_from_normal_readings(self):
        before = {"V1": self.snap((0, 1, 70.0, None), (1, 1, 20.0, 16), (2, 1, 72.0, None), (1, 2, 5.0, 16))}
        after = {"V1": self.snap((0, 1, 71.0, None), (1, 1, 30.0, 10), (2, 1, 74.0, None), (1, 2, 5.0, 8))}
        row = snapshot.compare_job_snapshots(before, after)[0]
        self.assertEqual([(c["object"], c["what"]) for c in row["settings"]], [("t1,2", "Priority in control"), ("t2,1", "Value")])
        self.assertEqual([c["object"] for c in row["readings"]], ["t0,1", "t1,1", "t1,1"])

    def test_controllers_that_cannot_be_compared_say_why(self):
        rows = snapshot.compare_job_snapshots(
            {"A": self.snap(), "B": {"error": "timed out"}, "C": self.snap(complete=False)}, {"B": self.snap(), "C": self.snap()})
        self.assertEqual([r["compared"] for r in rows], [False, False, True])
        self.assertIn("not in the after", rows[0]["problems"][0])
        self.assertIn("timed out", rows[1]["problems"][0])
        self.assertIn("incomplete", rows[2]["problems"][0])


class TrendRuleTests(unittest.TestCase):
    HEAD = {"every": 5, "started": "2026-12-22T23:59:50-06:00", "points": [
        {"controller": "V<1>", "name": "Temp", "units": "degF", "obj_type": "AI"}, {"controller": "V1", "name": "Fan", "units": "", "obj_type": "BO"}]}

    @staticmethod
    def samples(*rows):
        return [{"t": t, "ts": "2026-12-22T23:59:50-06:00", "v": list(v)} for t, *v in rows]

    def test_requests_are_checked(self):
        ok = {"points": ["a", "a", "b"], "every": "10", "minutes": "30"}
        self.assertEqual(trend.clean_trend(ok), {"name": "Trend", "points": ["a", "b"], "every": 10, "minutes": 30})
        for bad in ({"points": []}, {"points": [str(i) for i in range(13)]}, {"every": 1}, {"every": ""}, {"minutes": 0}, {"minutes": 99999},
                    {"every": 2, "minutes": 10000}):
            with self.assertRaises(ValueError):
                trend.clean_trend({**ok, **bad})

    def test_chart_escapes_names_breaks_at_gaps_and_steps_states(self):
        html = trend.trend_html(self.HEAD, self.samples((0, 70.0, 0), (5, 71.0, 0), (10, None, 1), (15, 72.0, 1), (60, 73.0, 1)))
        self.assertIn("V&lt;1&gt;", html)
        self.assertNotIn("V<1>", html)
        temp, fan = (p.split('class="line" d="')[1].split('"')[0] for p in html.split("<figure")[1:])
        self.assertEqual((temp.count("M"), temp.count("L")), (3, 1))
        self.assertEqual((fan.count("M"), fan.count("V")), (2, 3))
        self.assertIn("low 70, high 73, average 71.5, last 73, 1 missed", html)
        self.assertIn("changed 1 time, last 1", html)
        self.assertIn("<span>00:00:50</span>", html)  # past midnight

    def test_long_trends_are_thinned_but_keep_spikes(self):
        rows = [(i, 50.0, 0) for i in range(20000)]
        rows[12345] = (12345, 99.0, 0)
        html = trend.trend_html({**self.HEAD, "every": 1}, self.samples(*rows))
        self.assertLess(len(html), 60000)
        self.assertIn("high 99", html)
        self.assertRegex(html, r"L617\.\d ")

    def test_empty_and_unread_trends(self):
        self.assertIn("No readings yet", trend.trend_html(self.HEAD, []))
        self.assertIn("no readings", trend.trend_html(self.HEAD, self.samples((0, None, None))))
        self.assertIsNone(trend.clean_value(float("nan")))
        self.assertEqual(trend.clean_value(72.4000015), 72.4)


class CloseoutTests(JobCase):
    TEXT = HEAD + ("V1,77,Zone_Temp,AI-1,degF,0-100,1\nV1,77,Damper_Cmd,AO-1,%,0-100,\nV1,77,Setpoint,AV-1,degF,,\n"
                   "V2,78,Zone_Temp,AI-1,degF,0-100,1\n")

    def setUp(self):
        super().setUp()
        self.slug = self.job(self.TEXT)
        self.devs, self.fakes = {}, {}
        for name, inst in (("V1", 77), ("V2", 78)):
            self.devs[name] = dv.VirtualDevice(instance=inst)
            self.fakes[name] = self.fake(self.devs[name])
            self.post("/api/job/controllers/bind", job=self.slug, controller=name, ip="127.0.0.1", port=self.fakes[name].port)
        self.addCleanup(self.api.shutdown)

    def result(self, outcome, name="Damper_Cmd", **kw):
        p = next(p for p in self.state(self.slug)["points"] if p["name"] == name)
        return self.post("/api/job/result", job=self.slug, point=p["id"], address=p["address"], outcome=outcome, initials="JN", **kw)

    def wait(self, kind):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            s = self.api.get("/api/job/recording", {})[0][kind]
            if not s["running"]:
                return s
            time.sleep(0.01)
        self.fail(f"{kind} did not finish: {s}")

    def snapshot(self, label="Before", *controllers):
        got = self.post("/api/job/snapshot/start", job=self.slug, label=label, initials="JN", controllers=list(controllers or ("V1", "V2")))
        self.assertEqual(self.wait("snapshot")["error"], "")
        return got["id"]

    def get(self, path, **q):
        return self.api.get(f"/api/job/{path}", {"job": [self.slug], **{k: [str(v)] for k, v in q.items()}})[0]

    def test_failed_results_raise_issues_and_passing_closes_them(self):
        self.result("fail", note="stuck shut")
        self.result("fail", note="still stuck")
        found = self.state(self.slug)["issues"]
        self.assertEqual([(i["title"], i["controller"], i["status"], len(i["log"])) for i in found], [("Damper_Cmd: stuck shut", "V1", "open", 2)])
        self.result("pass")
        self.assertEqual(self.state(self.slug)["issues"][0]["status"], "closed")
        self.assertIn("still stuck", self.get("issues.csv"))

    def test_failed_functional_tests_raise_issues(self):
        test = self.post("/api/job/test/save", job=self.slug, test={"name": "Hot", "steps": [
            {"action": "check", "point": "Zone_Temp", "op": "at_least", "value": 500}]})["id"]
        text = self.state(self.slug)["tests"][0]["text"]
        with mock.patch.object(functest_runner, "POLL_S", 0.02):
            self.post("/api/job/test/start", job=self.slug, test=test, text=text, controllers=["V1", "V2"], initials="JN")
            self.api.runner._thread.join(10)
        self.assertEqual([(i["controller"], i["key"]) for i in self.state(self.slug)["issues"]], [("V1", f"test:{test}:V1"), ("V2", f"test:{test}:V2")])

    def test_jobs_from_earlier_versions_get_issues_for_their_failures(self):
        self.result("fail", note="stuck")
        self.result("fail", "Setpoint", note="wrong")
        self.result("pass", "Setpoint")
        db = sqlite3.connect(job_store.Job(self.slug).path)
        for table in ("issues", "snapshots", "snapshot_data", "trends", "samples", "signoffs"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
        db.close()
        self.assertEqual([i["title"] for i in self.state(self.slug)["issues"]], ["Damper_Cmd: stuck"])
        self.assertEqual(len(self.state(self.slug)["issues"]), 1)

    def test_issues_by_hand(self):
        one = self.post("/api/job/issue/save", job=self.slug, issue={"title": "No access"}, initials="JN")["id"]
        self.post("/api/job/issue/save", job=self.slug, id=one, issue={"status": "closed", "note": "ladder found"}, initials="AB")
        self.assertEqual([e["initials"] for e in self.state(self.slug)["issues"][0]["log"]], ["JN", "AB"])
        with self.assertRaises(job_store.JobError):
            self.post("/api/job/issue/save", job=self.slug, id=99, issue={"title": "x"}, initials="JN")

    def test_snapshots_find_what_changed(self):
        before = self.snapshot("Before")
        self.devs["V1"].points[(dv.OBJ_ANALOG_VALUE, 1)].value += 5
        after = self.snapshot("After")
        got = self.get("snapshot/compare", before=before, after=after)
        self.assertEqual([(c["controller"], [x["what"] for x in c["settings"]]) for c in got["controllers"]], [("V1", ["Value"]), ("V2", [])])
        self.assertEqual([(s["label"], [c["points"] > 0 for c in s["controllers"]]) for s in self.state(self.slug)["snapshots"]],
                         [("Before", [True, True]), ("After", [True, True])])
        json.dumps(got, allow_nan=False)
        self.post("/api/job/recording/remove", job=self.slug, kind="snapshot", id=before)
        with self.assertRaises(job_store.JobError):
            self.get("snapshot/compare", before=before, after=after)

    def test_a_controller_that_is_off_does_not_lose_the_others(self):
        self.fakes["V1"].close()
        real = self.api._verify_identity
        with mock.patch.object(self.api, "_verify_identity", side_effect=lambda p, w: real(p, w) if w["device_instance"] == 78 else (_ for _ in ()).throw(TimeoutError("no reply"))):
            self.snapshot()
        heads = self.state(self.slug)["snapshots"][0]["controllers"]
        self.assertEqual([(c["name"], c["error"]) for c in heads], [("V1", "no reply"), ("V2", "")])

    def test_snapshots_and_tests_do_not_overlap(self):
        with mock.patch.object(type(self.api.runner), "running", return_value=True), self.assertRaisesRegex(ValueError, "functional test"):
            self.post("/api/job/snapshot/start", job=self.slug, label="x", initials="JN", controllers=["V1"])
        with mock.patch.object(type(self.api.snapshots), "running", return_value=True), self.assertRaisesRegex(ValueError, "snapshot"):
            self.post("/api/job/test/start", job=self.slug, test=1, text=[], controllers=["V1"], initials="JN")

    def start_trend(self, minutes=1.0, every=2, **kw):
        ids = [p["id"] for p in self.state(self.slug)["points"] if p["name"] in ("Zone_Temp", "Damper_Cmd")]
        return self.post("/api/job/trend/start", **{
            "job": self.slug, "points": ids, "every": every, "minutes": minutes, "initials": "JN", "name": "Warm up", **kw})["id"]

    def test_trend_records_until_stopped(self):
        one = self.start_trend()
        with self.assertRaisesRegex(ValueError, "already being recorded"):
            self.start_trend()
        with self.assertRaisesRegex(ValueError, "stop this trend"):
            self.post("/api/job/recording/remove", job=self.slug, kind="trend", id=one)
        end = time.monotonic() + 5
        while self.api.trends.status()["count"] < 1 and time.monotonic() < end:
            time.sleep(0.01)
        self.post("/api/job/trend/stop")
        self.wait("trend")
        got = self.get("trend", trend=one)
        self.assertEqual((got["trend"]["reason"], got["count"]), ("stopped", 1))
        self.assertEqual([type(v) for v in got["samples"][0]["v"]], [float] * 3)
        self.assertEqual(self.get("trend.csv", trend=one).splitlines()[0].lstrip("\ufeff"), "Time,V1 Zone_Temp (degF),V1 Damper_Cmd (%),V2 Zone_Temp (degF)")
        self.post("/api/job/recording/remove", job=self.slug, kind="trend", id=one)
        self.assertEqual(self.state(self.slug)["trends"], [])

    def test_trend_finishes_and_a_silent_controller_leaves_blanks(self):
        def read(point, _where):
            asked.append(point["controller"])
            if point["controller"] == "V1":
                raise TimeoutError
            return 70.0
        asked = []
        with mock.patch.object(self.api, "read_value", side_effect=read), mock.patch.object(functest_runner, "POLL_S", 0.02):
            one = self.start_trend(minutes=0.01)
            self.assertIn("V1 did not answer", self.wait("trend")["missed"])
        got = self.get("trend", trend=one)
        self.assertEqual((got["trend"]["reason"], got["samples"][0]["v"], asked), ("finished", [None, None, 70.0], ["V1", "V2"]))

    def test_report_holds_what_was_chosen_and_escapes_it(self):
        self.result("fail", note="<script>alert(1)</script>")
        before, after = self.snapshot("Before"), None
        self.devs["V1"].points[(dv.OBJ_ANALOG_VALUE, 1)].value += 5
        after = self.snapshot("After")
        one = self.start_trend(minutes=0.01)
        self.wait("trend")
        self.post("/api/job/report/save", job=self.slug, report={
            "client": "A & B", "notes": "Line 1", "before": before, "after": after, "trends": [one, 999]})
        html = self.get("report.html")
        for want in ("A &amp; B", "Line 1", "&lt;script&gt;", "What changed", "Warm up", "1 point failed", "3 points not checked", "1 issue not closed"):
            self.assertIn(want, html)
        self.assertNotIn("<script>", html)
        self.post("/api/job/report/save", job=self.slug, report={"sections": ["checkout"]})
        html = self.get("report.html")
        self.assertIn("Point checkout", html)
        for gone in ("What changed", "Warm up", "<h2>Issues"):
            self.assertNotIn(gone, html)

    def test_signoff_says_what_it_covered_and_when_the_job_moved_on(self):
        with self.assertRaisesRegex(ValueError, "name"):
            self.post("/api/job/signoff", job=self.slug, name=" ")
        asked = self.post("/api/job/signoff", job=self.slug, name="Pat Lee")
        self.assertIn("4 points not checked", asked["confirm"])
        self.assertEqual(self.state(self.slug)["signoffs"], [])
        one = self.post("/api/job/signoff", job=self.slug, name="Pat Lee", role="CxA", confirm=True)["id"]
        self.assertTrue(self.state(self.slug)["signoffs"][0]["current"])
        self.assertIn("0 of 4 points done", self.get("report.html"))
        self.assertNotIn("changed since", self.get("report.html"))
        self.result("pass")
        self.assertFalse(self.state(self.slug)["signoffs"][0]["current"])
        self.assertIn("changed since", self.get("report.html"))
        self.post("/api/job/signoff/withdraw", job=self.slug, id=one)
        self.assertNotIn("Pat Lee", self.get("report.html"))
        self.assertEqual(len(job_store.Job(self.slug).load()["signoffs"]), 1)

    def test_a_point_left_overridden_is_outstanding(self):
        p = next(p for p in self.state(self.slug)["points"] if p["name"] == "Damper_Cmd")
        where = {"job": self.slug, "point": p["id"], "address": p["address"]}
        self.post("/api/job/point/command", value=40, **where)
        self.assertIn("1 point still overridden by BACnetTools", self.state(self.slug)["summary"]["outstanding"])
        self.assertIn("still overridden", self.post("/api/job/signoff", job=self.slug, name="Pat")["confirm"])
        self.post("/api/job/point/release", **where)
        self.assertNotIn("overridden", self.get("report.html"))

    def test_a_finished_job_has_nothing_outstanding(self):
        for p in self.state(self.slug)["points"]:
            self.post("/api/job/result", job=self.slug, point=p["id"], address=p["address"], outcome="pass", initials="JN")
        self.assertIn("Nothing outstanding", self.get("report.html"))
        self.assertTrue(self.post("/api/job/signoff", job=self.slug, name="Pat")["ok"])

    def test_report_is_served_as_a_page_and_closing_ends_a_trend(self):
        srv = make_server(self.mgr, port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/api/job/report.html?job={self.slug}") as r:
            self.assertIn("text/html", r.headers["Content-Type"])
            self.assertIn("inline", r.headers["Content-Disposition"])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{base}/api/job/trend?job={self.slug}")
        self.assertEqual(caught.exception.code, 400)
        caught.exception.close()
        self.start_trend()
        srv.shutdown()
        srv.server_close()
        self.assertEqual(self.state(self.slug)["trends"][0]["reason"], "stopped")


class ReportRuleTests(unittest.TestCase):
    def test_details_default_to_everything_but_the_steps(self):
        self.assertEqual(cxreport.clean_details({})["sections"], [s for s in cxreport.SECTIONS if s != "steps"])
        self.assertEqual(cxreport.clean_details({"sections": []})["sections"], [])


if __name__ == "__main__":
    unittest.main()
