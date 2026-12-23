"""Point checkout: list parsing, revisions, job files, and tracked commands."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from bacnet_tools import device as dv
from bacnet_tools import job_api, job_store
from bacnet_tools import pointlist as pl
from bacnet_tools.web import WorkbenchManager, _parse_dadr, make_server
from tests.test_safety_fixes import DeviceCase

HEAD = "Controller,Device ID,Point Name,Address,Units,Range,Tol\n"


def parse(text, controller=""):
    rows = pl.parse_table(text)
    cols = pl.guess_columns(rows)
    return pl.read_points(rows, cols["header_row"], cols["mapping"], controller)


def with_ids(points):
    return [{**dict.fromkeys(pl.EDITABLE_FIELDS), **p, "id": f"x-{i}", "active": True, "retest": ""} for i, p in enumerate(points, 1)]


class ParseTests(unittest.TestCase):
    def test_addresses(self):
        for text, want in {
            "AI-1": ("AI", 1), "ai 12": ("AI", 12), "Analog Input:3": ("AI", 3), "analog-output,4": ("AO", 4),
            "DI5": ("BI", 5), "MSV_2": ("MSV", 2), "0,7": ("AI", 7), "TBD": None, "AI": None, "XX-1": None, "AI-4194303": None,
        }.items():
            self.assertEqual(pl.parse_address(text), want, text)

    def test_excel_paste_with_title_rows_headings_and_merged_controllers(self):
        res = parse("Tower Points List\n\nPanel\tTag\tObject\tEng. Units\tRange\n"
                    "VAV-1\tZN-T\tAI-1\t°F\t-40 to 240\n\tDPR\tAO-1\t%\t0-100\nVAV-2\n\tZN-T\tAI-1\tDeg F\t\n")
        self.assertEqual(res["errors"], [])
        self.assertEqual([(p["controller"], p["name"], pl.format_address(p), p["min"], p["max"]) for p in res["points"]], [
            ("VAV-1", "ZN-T", "AI-1", -40, 240), ("VAV-1", "DPR", "AO-1", 0, 100), ("VAV-2", "ZN-T", "AI-1", None, None)])

    def test_bad_rows_are_reported_by_spreadsheet_row(self):
        res = parse(HEAD + "V1,1,A,AI-1,F,0-100,1\nV1,1,A,AI-2,F,,\nV1,1,B,AI-3,F,zero,\nV1,1,,AI-4,,,\nV1,1,C,TBD,,,\nV1,1,D,AI-1,,,\n")
        self.assertEqual([e.split(":")[0] for e in res["errors"]], ["row 3", "row 4 (B)", "row 5"])
        self.assertTrue(any("row 6 (C)" in w for w in res["warnings"]))
        self.assertTrue(any("also on row 2" in w for w in res["warnings"]))
        self.assertEqual(res["points"][1]["extra"]["Address"], "TBD")

    def test_numbers(self):
        self.assertEqual([pl._number(t) for t in ("1,200", "50%", "", "n/a", "2.50")], [1200, 50, None, None, 2.5])
        for bad in ("0,5", "nan", "inf", "1_0", "about 3"):
            with self.assertRaises(ValueError):
                pl._number(bad)

    def test_unit_spellings(self):
        for a, b in (("°F", "degF"), ("Deg F", "F"), ("percent", "%"), ("In. W.C.", "inH2O"), ("CFM", "cfm"), ("no-units", "")):
            self.assertEqual(pl.unit_key(a), pl.unit_key(b), a)
        self.assertNotEqual(pl.unit_key("degF"), pl.unit_key("degC"))


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.points = with_ids(parse(
            HEAD + "V1,1,Temp,AI-1,F,0-100,1\nV1,1,Flow,AI-2,cfm,0-500,\nV2,2,Temp,AI-1,F,0-100,1\n")["points"])
        self.tested = {"x-1", "x-2", "x-3"}

    def plan(self, text, **kw):
        return pl.plan_revision(self.points, parse(text)["points"], self.tested, **kw)

    def test_same_list_changes_nothing(self):
        self.assertEqual(self.plan(HEAD + "V1,1,Temp,AI-1,degF,0-100,1\nV1,1,Flow,AI-2,CFM,0-500,\n")["counts"]["retest"], 0)
        again = pl.plan_revision(self.points, parse(pl.points_csv(self.points))["points"], self.tested)
        self.assertEqual((again["changes"], [p["id"] for p in again["points"]]), ([], ["x-1", "x-2", "x-3"]))

    def test_address_units_and_range_need_a_retest_but_a_rename_does_not(self):
        for row, retest in (("Temp,AI-5,F,0-100,1", True), ("Temp,AI-1,C,0-100,1", True), ("Temp,AI-1,F,0-120,1", True),
                            ("Zone Temp,AI-1,F,0-100,1", False), ("Temp,AI-1,F,0-100,2", False)):
            plan = self.plan(HEAD + f"V1,1,{row}\nV1,1,Flow,AI-2,cfm,0-500,\n")
            self.assertEqual((plan["counts"]["changed"], plan["counts"]["added"], bool(plan["counts"]["retest"])), (1, 0, retest), row)
            self.assertEqual(plan["points"][0]["id"], "x-1")
        renamed = HEAD + "V1,1,Zone Temp,AI-1,F,0-100,1\nV1,1,Flow,AI-2,cfm,0-500,\n"
        self.assertEqual(self.plan(renamed, retest_renamed=True)["counts"]["retest"], 1)

    def test_swapped_addresses_both_need_a_retest(self):
        plan = self.plan(HEAD + "V1,1,Temp,AI-2,F,0-100,1\nV1,1,Flow,AI-1,cfm,0-500,\n")
        self.assertEqual(plan["counts"]["retest"], 2)

    def test_partial_list_only_removes_from_its_own_controllers(self):
        plan = self.plan(HEAD + "V1,1,Temp,AI-1,F,0-100,1\n")
        self.assertEqual([(c["kind"], c["name"]) for c in plan["changes"]], [("removed", "Flow")])
        self.assertEqual(plan["kept_controllers"], ["V2"])
        self.assertEqual(self.plan(HEAD + "V1,1,Temp,AI-1,F,0-100,1\n", remove_unlisted_controllers=True)["counts"]["removed"], 2)

    def test_moving_one_point_leaves_its_old_controller_alone(self):
        moved = [{**self.points[0], "controller": "V2", "name": "Temp B"}]
        plan = pl.plan_revision(self.points, moved, self.tested)
        self.assertEqual([p["name"] for p in plan["points"] if p["active"] and p["controller"] == "V1"], ["Flow"])
        self.assertEqual(plan["counts"]["retest"], 0)  # still device 1
        no_dev = [{**moved[0], "device_instance": None}]
        self.assertEqual(pl.plan_revision(self.points, no_dev, self.tested)["counts"]["retest"], 1)

    def test_removed_point_comes_back_with_its_results_and_a_retest(self):
        gone = pl.plan_revision(self.points, self.points[1:], self.tested, remove_unlisted_controllers=True)["points"]
        back = pl.plan_revision(gone, [{k: v for k, v in self.points[0].items() if k != "id"}], self.tested)
        self.assertEqual((back["changes"][0]["kind"], back["counts"]["retest"]), ("restored", 1))
        self.assertEqual(sum(p["id"] == "x-1" for p in back["points"]), 1)

    def test_missing_columns_keep_their_values_and_own_columns_survive(self):
        plan = self.plan("Controller,Point,Address,Wire Tag\nV1,Temp,AI-1,W-101\nV1,Flow,AI-2,\n")
        p = plan["points"][0]
        self.assertEqual((p["units"], p["max"], p["tolerance"], p["extra"]["Wire Tag"]), ("F", 100, 1, "W-101"))
        self.assertEqual(plan["counts"]["retest"], 0)
        self.assertIn("W-101", pl.points_csv(plan["points"]))

    def test_rows_copied_in_excel_with_repeated_ids_are_new_points(self):
        text = f"{pl.ID_HEADER},Controller,Point,Address\nx-1,V1,Temp,AI-1\nx-1,V3,Temp,AI-1\nx-2,V1,Flow,AI-2\n"
        plan = self.plan(text)
        self.assertEqual([(c["kind"], c["controller"]) for c in plan["changes"]], [("added", "V3")])

    def test_copy_controller_renames_only_whole_names(self):
        pts = with_ids(parse(HEAD + "VAV-1,1,VAV-1 Temp,AI-1,F,,\nVAV-1,1,VAV-10 Link,AI-2,F,,\n")["points"])
        out = pl.copy_controller(pts, "VAV-1", [("VAV-2", 2)])
        self.assertEqual([(p["name"], p["device_instance"]) for p in out], [("VAV-2 Temp", 2), ("VAV-10 Link", 2)])
        with self.assertRaises(ValueError):
            pl.copy_controller(pts, "VAV-1", [("vav-1", 3)])


class CheckTests(unittest.TestCase):
    def test_check_reading(self):
        p = {"min": 0, "max": 100, "tolerance": 1}
        self.assertEqual([pl.check_reading(p, 70.0, m)["ok"] for m in ("70.9", "71.5", "")], [True, False, None])
        self.assertIs(pl.check_reading(p, 120.0, 120)["ok"], False)
        self.assertIsNone(pl.check_reading({}, 70.0, 75)["ok"])

    def test_compare_with_device(self):
        pts = with_ids(parse(HEAD + "V,1,Temp,AI-1,C,,\nV,1,Flow,AI-9,,,\nV,1,Gone,AI-8,,,\n")["points"])
        walked = {"complete": True, "warnings": [], "objects": [
            {"obj_type": 0, "instance": 1, "name": "Temp", "unit_name": "degF"},
            {"obj_type": 0, "instance": 2, "name": "Flow", "unit_name": "cfm"},
            {"obj_type": 1, "instance": 1, "name": "Damper", "unit_name": "%"},
        ]}
        res = pl.compare_with_device(pts, walked)
        self.assertEqual([(r["kind"], r["name"]) for r in res["rows"]],
                         [("units", "Temp"), ("missing", "Flow"), ("missing", "Gone"), ("extra", "Damper")])
        self.assertEqual(res["rows"][1]["suggest"], {"obj_type": "AI", "instance": 2})
        partial = pl.compare_with_device(pts, {**walked, "complete": False})
        self.assertIn("only partly read", partial["rows"][2]["detail"])


class JobCase(DeviceCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"BACNET_TOOLS_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.mgr = WorkbenchManager()
        self.api = job_api.JobApi(self.mgr)

    def post(self, path, **body):
        return self.api.post(path, body)

    def job(self, text):
        slug = self.post("/api/jobs/create", name="Main St Tower")["job"]
        self.load(slug, text)
        return slug

    def load(self, slug, text, **kw):
        rev = self.post("/api/job/points/preview", job=slug, text=text, **kw)["plan"]["revision"]
        return self.post("/api/job/points/apply", job=slug, text=text, revision=rev, **kw)

    def state(self, slug):
        return self.api.get("/api/job", {"job": [slug]})[0]


class JobStoreTests(JobCase):
    TEXT = HEAD + "V1,1,Temp,AI-1,F,0-100,1\n"

    def result(self, slug, **kw):
        p = self.state(slug)["points"][0]
        body = {"job": slug, "point": p["id"], "address": p["address"], "outcome": "pass", "initials": "JN", **kw}
        return self.post("/api/job/result", **body)

    def test_results_survive_reopening_and_are_never_overwritten(self):
        slug = self.job(self.TEXT)
        self.result(slug, outcome="fail", note="reads high", value=80.0)
        self.result(slug, value=70.0)
        self.api = job_api.JobApi(WorkbenchManager())
        self.assertEqual(self.state(slug)["points"][0]["status"], "pass")
        history = self.api.get("/api/job/history.csv", {"job": [slug]})[0]
        self.assertIn("reads high", history)
        self.assertEqual(len(history.strip().splitlines()), 3)

    def test_revision_flags_a_retest_and_a_new_result_clears_it(self):
        slug = self.job(self.TEXT)
        self.result(slug)
        self.load(slug, HEAD + "V1,1,Temp,AI-3,F,0-100,1\n")
        p = self.state(slug)["points"][0]
        self.assertEqual((p["status"], p["retest"]), ("retest", "address AI-1 to AI-3"))
        with self.assertRaises(job_store.JobError):
            self.result(slug, address="AI-1")  # a screen opened before the revision
        self.result(slug)
        self.assertEqual(self.state(slug)["points"][0]["status"], "pass")

    def test_stale_preview_and_rows_with_errors_are_refused(self):
        slug = self.job(self.TEXT)
        new = self.TEXT + "V1,1,Flow,AI-2,cfm,,\n"
        rev = self.post("/api/job/points/preview", job=slug, text=new)["plan"]["revision"]
        self.post("/api/job/points/edit", job=slug, id=None, fields={"controller": "V1", "name": "Other"})
        with self.assertRaisesRegex(ValueError, "preview it again"):
            self.post("/api/job/points/apply", job=slug, text=new, revision=rev)
        with self.assertRaisesRegex(ValueError, "rows with errors"):
            self.post("/api/job/points/apply", job=slug, text=self.TEXT + "V1,1,X,AI-2,,bad,\n", revision=rev + 1)
        self.assertEqual(len(self.state(slug)["points"]), 2)

    def test_edit_keeps_other_fields_and_remove_keeps_results(self):
        slug = self.job(self.TEXT)
        pid = self.state(slug)["points"][0]["id"]
        self.result(slug)
        self.assertFalse(self.post("/api/job/points/edit", job=slug, id=pid, fields={"description": "Zone"})["retest"])
        p = self.state(slug)["points"][0]
        self.assertEqual((p["description"], p["max"], p["address"], p["status"]), ("Zone", 100, "AI-1", "pass"))
        self.assertTrue(self.post("/api/job/points/edit", job=slug, id=pid, fields={"max": "150"})["retest"])
        for bad in ({"instance": ""}, {"name": ""}, {"min": "x"}, {"active": False}):
            with self.assertRaises(ValueError):
                self.post("/api/job/points/edit", job=slug, id=pid, fields=bad)
        self.post("/api/job/points/remove", job=slug, ids=[pid])
        self.assertEqual(self.state(slug)["points"], [])
        self.assertEqual(len(job_store.Job(slug).load()["results"]), 1)

    def test_unusual_titles_are_remembered(self):
        slug = self.post("/api/jobs/create", name="B2")["job"]
        text = "Where,What\nV1,Temp\n"
        self.assertIsNone(self.post("/api/job/points/preview", job=slug, text=text)["plan"])
        self.load(slug, text, header_row=0, mapping={"controller": 0, "name": 1})
        self.assertEqual(self.post("/api/job/points/preview", job=slug, text=text)["plan"]["counts"]["unchanged"], 1)

    def test_job_files_are_checked(self):
        slug = self.job(self.TEXT)
        with self.assertRaises(ValueError):
            self.post("/api/jobs/create", name="Main St  Tower")
        for bad in ("../profiles/x", "", "nope"):
            with self.assertRaises(ValueError):
                job_store.Job(bad)
        db = sqlite3.connect(job_store.Job(slug).path)
        db.execute("PRAGMA user_version=99")
        db.close()
        with self.assertRaisesRegex(ValueError, "newer version"):
            self.state(slug)
        self.assertIn("newer version", job_store.list_jobs()[0]["error"])


class CheckoutTests(JobCase):
    TEXT = HEAD + ("V1,77,Zone_Temp,AI-1,degF,0-100,1\nV1,77,Damper_Cmd,AO-1,%,0-100,\n"
                   "V1,77,Fan_Cmd,BO-1,,,\nV1,77,Mode,MSV-1,,,\n")

    def setUp(self):
        super().setUp()
        self.dev = dv.VirtualDevice(instance=77)
        self.fake_dev = self.fake(self.dev)
        self.slug = self.job(self.TEXT)
        self.bind()
        self.ids = {p["name"]: p["id"] for p in self.state(self.slug)["points"]}

    def bind(self):
        return self.post("/api/job/controllers/bind", job=self.slug, controller="V1", ip="127.0.0.1", port=self.fake_dev.port)

    def on(self, action, name, **kw):
        return self.post(f"/api/job/point/{action}", job=self.slug, point=self.ids[name], **kw)

    def slots(self, ot=dv.OBJ_ANALOG_OUTPUT):
        return self.dev.points[(ot, 1)].priority_array

    def test_read_command_release_and_pass(self):
        r = self.on("read", "Zone_Temp", measured=72)
        self.assertEqual((r["object"]["present_value"], r["check"]["ok"]), (72.5, True))
        r = self.on("command", "Damper_Cmd", value=80)
        self.assertEqual((r["object"]["present_value"], r["object"]["ours"], r["warning"]), (80.0, True, ""))
        self.assertEqual(len(self.mgr.ledger.active()), 1)
        passed = {"job": self.slug, "point": self.ids["Damper_Cmd"], "address": "AO-1", "outcome": "pass", "initials": "JN"}
        with self.assertRaisesRegex(ValueError, "release"):
            self.post("/api/job/result", **passed)
        self.on("release", "Damper_Cmd")
        self.assertEqual((self.slots()[7], self.mgr.ledger.active()), (None, []))
        self.assertTrue(self.post("/api/job/result", **passed)["ok"])

    def test_binary_and_multistate_commands_and_release_all(self):
        self.on("command", "Fan_Cmd", value=0)
        self.on("command", "Mode", value=3)
        self.assertEqual((self.slots(dv.OBJ_BINARY_OUTPUT)[7], self.slots(dv.OBJ_MULTI_STATE_VALUE)[7]), (0, 3))
        self.assertTrue(self.mgr.release_overrides()["ok"])
        self.assertEqual((self.slots(dv.OBJ_BINARY_OUTPUT)[7], self.slots(dv.OBJ_MULTI_STATE_VALUE)[7]), (None, None))

    def test_refused_commands_write_nothing(self):
        for name, value in (("Damper_Cmd", 120), ("Damper_Cmd", "nan"), ("Fan_Cmd", 2), ("Mode", 1.5), ("Zone_Temp", 5)):
            with self.assertRaises(ValueError):
                self.on("command", name, value=value)
        self.mgr.read_only = True
        with self.assertRaises(PermissionError):
            self.on("command", "Damper_Cmd", value=5)
        self.assertEqual((self.slots(), self.mgr.ledger.all_entries()), ([None] * 16, []))

    def test_someone_elses_override_needs_agreement(self):
        self.slots()[7] = 33.0
        self.assertIn("33", self.on("command", "Damper_Cmd", value=50)["confirm"])
        self.assertIn("confirm", self.on("release", "Damper_Cmd"))
        self.assertEqual(self.slots()[7], 33.0)
        self.assertTrue(self.on("command", "Damper_Cmd", value=50, confirm=True)["ok"])

    def test_higher_priority_is_reported(self):
        self.slots()[4] = 10.0
        self.assertIn("priority 5", self.on("command", "Damper_Cmd", value=50)["warning"])

    def test_another_device_at_the_address_is_never_written(self):
        self.dev.instance = 78
        for action, kw in (("command", {"value": 5}), ("release", {"confirm": True})):
            with self.assertRaisesRegex(ValueError, "no longer device 77"):
                self.on(action, "Damper_Cmd", **kw)
        self.assertEqual(self.slots(), [None] * 16)
        with self.assertRaisesRegex(ValueError, "did not answer as device 77"):
            self.bind()
        with mock.patch.object(job_api, "read_property", return_value={"ok": True, "value": (dv.OBJ_DEVICE, 78)}):
            with self.assertRaisesRegex(ValueError, "is instance 78, but the list has 77"):
                self.bind()

    def test_unanswered_command_is_kept_in_the_ledger(self):
        with mock.patch.object(job_api, "write_property", side_effect=TimeoutError("no reply")):
            with self.assertRaises(TimeoutError):
                self.on("command", "Damper_Cmd", value=5)
        self.assertEqual([e["confirmed"] for e in self.mgr.ledger.active()], [False])

    def test_point_without_priority_array_is_not_commanded(self):
        self.dev.points[(dv.OBJ_ANALOG_OUTPUT, 1)].writable = False
        with self.assertRaisesRegex(ValueError, "no priority array"):
            self.on("command", "Damper_Cmd", value=5)

    def test_new_device_instance_in_the_list_drops_the_link(self):
        self.load(self.slug, self.TEXT.replace(",77,", ",80,"))
        self.assertIsNone(self.state(self.slug)["controllers"][0]["binding"])
        with self.assertRaisesRegex(ValueError, "not been found"):
            self.on("read", "Zone_Temp")

    def test_compare(self):
        res = self.post("/api/job/controllers/compare", job=self.slug, controller="V1")
        kinds = {(r["kind"], r["name"]) for r in res["rows"]}
        self.assertIn(("name", "Mode"), kinds)
        self.assertIn(("extra", "Supply_Air_Temp"), kinds)
        self.assertEqual(res["matched"], 3)

    def test_find_links_by_instance_and_skips_duplicates(self):
        dev = {"ip": "127.0.0.1", "port": 1, "instance": 77, "snet": 5, "sadr": "10"}
        with mock.patch.object(job_api, "discover_with_meta", return_value=([dev], False)):
            self.assertEqual(self.post("/api/job/controllers/find", job=self.slug)["linked"], ["V1"])
        with mock.patch.object(job_api, "discover_with_meta", return_value=([dev, {**dev, "ip": "10.0.0.2"}], False)):
            res = self.post("/api/job/controllers/find", job=self.slug)
        self.assertEqual((res["linked"], res["duplicates"][0]["name"]), ([], "V1"))

    def test_routed_station_address_reaches_the_ledger_correctly(self):
        for hexa in ("10", "05", "ff", "0a0b0c0d0e0f", "010203040506"):
            self.assertEqual(_parse_dadr(job_api._ledger_dadr(hexa)).hex(), hexa)


class JobWebTests(JobCase):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.mgr, "127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def http(self, path, body=None, token=True):
        headers = {"X-BACnet-Token": self.mgr.token} if token else {}
        data = None if body is None else json.dumps(body).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data, headers), timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def test_pages_and_api(self):
        self.assertEqual([self.http(p)[0] for p in ("/job", "/job.js")], [200, 200])
        self.assertEqual(self.http("/api/jobs/create", {"name": "A"}, token=False)[0], 403)
        self.assertEqual(json.loads(self.http("/api/jobs/create", {"name": "A"})[1])["job"], "A")
        self.assertEqual(json.loads(self.http("/api/jobs")[1])["jobs"][0]["name"], "A")
        paths = ("/api/job?job=zz", "/api/job/nope?job=A", "/api/job/points.csv?job=A")
        self.assertEqual([self.http(p)[0] for p in paths], [400, 404, 200])
        self.assertEqual([self.http("/api/job/nope", {})[0], self.http("/api/job/result", {})[0]], [404, 400])
        self.mgr.read_only = True
        self.assertEqual(self.http("/api/job/point/command", {"job": "A"})[0], 403)

    def test_template_can_be_imported(self):
        res = parse(self.http("/api/job/template.csv")[1].decode("utf-8"))
        self.assertEqual((len(res["points"]), res["errors"], res["warnings"]), (7, [], []))


if __name__ == "__main__":
    unittest.main()
