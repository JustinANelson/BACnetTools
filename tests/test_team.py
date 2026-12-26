"""Sharing a job between techs: merge rules, the shared folder, and what everyone ends up with."""

import contextlib
import datetime
import gzip
import importlib.util
import itertools
import json
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bacnet_tools import job_store, job_sync, teamsync
from bacnet_tools.job_store import Job, JobError
from tests.test_job_checkout import HEAD, JobCase

LIST = HEAD + "V1,1,Temp,AI-1,F,0-100,1\nV1,1,Damper,AO-1,%,0-100,2\nV2,2,Temp,AI-1,F,0-100,1\n"


def ver(data, ts="1", **v):
    return {"v": v, "ts": ts, "by": "X", "data": data}


class MergeRuleTests(unittest.TestCase):
    def merge(self, *versions):
        return teamsync.merge_versions(list(versions), float)

    def test_a_newer_version_replaces_what_it_knew_about(self):
        old, new = ver("old", a=1), ver("new", a=1, b=1)
        self.assertEqual(self.merge(new, old), [new])
        self.assertEqual(self.merge(old, new, old), [new])

    def test_separate_changes_are_both_kept_and_the_later_one_is_used(self):
        a, b = ver("a", "5", a=2), ver("b", "9", a=1, b=1)
        self.assertEqual([x["data"] for x in self.merge(a, b)], ["b", "a"])
        self.assertTrue(teamsync.must_choose("designs/V1", self.merge(a, b)))
        self.assertFalse(teamsync.must_choose("devices/V1", self.merge(a, b)))
        self.assertFalse(teamsync.must_choose("designs/V1", self.merge(a, ver("a", "9", b=1))))

    def test_the_order_of_merging_does_not_matter(self):
        rng = random.Random(4)
        for _ in range(200):
            versions = [ver(n, str(rng.randrange(3)), **{c: rng.randrange(1, 4) for c in rng.sample("abc", rng.randrange(1, 4))}) for n in range(4)]
            whole = self.merge(*versions)
            x, y, z, w = rng.sample(versions, 4)
            self.assertEqual({teamsync.canonical(q["v"]) for q in self.merge(*self.merge(x, y), *self.merge(z, w, x))},
                             {teamsync.canonical(q["v"]) for q in whole})

    def test_row_numbers_never_repeat_across_copies_and_stay_exact_in_a_browser(self):
        self.assertNotEqual(teamsync.new_row_id(1000, 0, 1), teamsync.new_row_id(1000, 0, 2))
        ahead = teamsync.new_row_id(9000, 0, 5)
        self.assertGreater(teamsync.new_row_id(1000, ahead, 1), ahead)  # this computer's clock is behind
        in_2040 = (datetime.datetime(2040, 1, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000) - job_store._ID_EPOCH_MS
        self.assertLess(teamsync.new_row_id(int(in_2040), 0, teamsync.COPIES - 1), 2 ** 53)


class TeamCase(JobCase):
    """Three techs, each with their own computer, and one synced folder."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.shared = self.root / "Dropbox"
        self.shared.mkdir()
        self.homes = {}
        ticks = itertools.count(1)
        start = datetime.datetime(2026, 12, 28, 8, tzinfo=datetime.timezone.utc)

        def now():
            return start + datetime.timedelta(seconds=next(ticks))

        for target, fake in (
            ("bacnet_tools.job_store._now", lambda: now().isoformat(timespec="seconds")),
            ("bacnet_tools.job_sync._utc", lambda: now().isoformat(timespec="milliseconds")),
        ):
            p = mock.patch(target, fake)
            p.start()
            self.addCleanup(p.stop)
        clock = mock.patch.object(job_store, "time", mock.Mock(time_ns=lambda: int(now().timestamp() * 1e9)))
        clock.start()
        self.addCleanup(clock.stop)
        self.slug = {}

    @contextlib.contextmanager
    def at(self, who):
        home = self.homes.setdefault(who, self.root / f"pc-{who}")
        with mock.patch.dict(os.environ, {"BACNET_TOOLS_HOME": str(home)}):
            yield

    def start(self, *others, text=LIST):
        with self.at("A"):
            self.slug["A"] = self.job(text)
            self.post("/api/job/team/share", job=self.slug["A"], folder=str(self.shared), initials="A")
        for who in others:
            self.join(who)

    @property
    def folder(self):
        return next(p for p in self.shared.iterdir() if p.is_dir())

    def join(self, who):
        with self.at(who):
            self.slug[who] = self.post("/api/job/team/join", folder=str(self.folder), initials=who)["job"]

    def sync(self, *people, **kw):
        for who in people:
            with self.at(who):
                out = self.post("/api/job/team/sync", job=self.slug[who], **kw)
        return out

    def everyone_synced(self, *people):
        self.sync(*people)
        self.sync(*people)

    def look(self, who):
        with self.at(who):
            return self.state(self.slug[who])

    def record(self, who, name, controller="V1", **kw):
        with self.at(who):
            p = next(p for p in self.state(self.slug[who])["points"] if (p["controller"], p["name"]) == (controller, name))
            body = {"point": p["id"], "address": p["address"], "outcome": "pass", "initials": who, **kw}
            return self.post("/api/job/result", job=self.slug[who], **body)

    def status(self, who, name, controller="V1"):
        return next(p["status"] for p in self.look(who)["points"] if (p["controller"], p["name"]) == (controller, name))

    def edit(self, who, name, controller="V1", **fields):
        with self.at(who):
            p = next(p for p in self.state(self.slug[who])["points"] if (p["controller"], p["name"]) == (controller, name))
            return self.post("/api/job/points/edit", job=self.slug[who], id=p["id"], fields={**{f: p[f] for f in ("name", "controller")}, **fields})

    def assert_same(self, *people):
        """Everyone sees the same job, whatever is only about their own computer."""
        states = []
        for who in people:
            s = self.look(who)
            for own in ("team", "path", "job"):
                s.pop(own)
            states.append(s)
        for other in states[1:]:
            for part in states[0]:
                self.assertEqual(states[0][part], other[part], part)


class TeamTests(TeamCase):
    def test_everyone_gets_everyones_results(self):
        self.start("B", "C")
        self.record("A", "Temp")
        self.record("B", "Damper", outcome="fail", note="stuck")
        self.record("C", "Temp", "V2")
        self.everyone_synced("A", "B", "C")
        self.assert_same("A", "B", "C")
        self.assertEqual([self.status("C", "Temp"), self.status("C", "Damper"), self.status("C", "Temp", "V2")], ["pass", "fail", "pass"])
        issue, = self.look("A")["issues"]
        self.assertEqual((issue["no"], issue["status"]), ("B-1", "open"))

    def test_syncing_again_changes_nothing(self):
        self.start("B")
        self.record("B", "Temp", outcome="fail", note="off")
        self.everyone_synced("A", "B")
        self.sync("A", "B")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        for who in "ABAB":
            out = self.sync(who)
            self.assertEqual((out["news"], out["sent"], out["problems"]), ({}, False, []))
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before)

    def test_each_copy_only_ever_writes_its_own_file(self):
        self.start("B")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        self.record("B", "Temp")
        self.sync("B")
        changed = [p.name for p in self.folder.iterdir() if p.read_bytes() != before.get(p.name)]
        self.assertEqual(len(changed), 1)
        self.assertEqual(sorted(before), sorted(p.name for p in self.folder.iterdir()))

    def test_the_later_result_counts_and_settles_the_issue(self):
        self.start("B")
        self.record("A", "Temp", outcome="fail", note="reads high")
        self.record("B", "Temp")  # B never saw the failure
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        issue, = self.look("B")["issues"]
        self.assertEqual((self.status("A", "Temp"), issue["status"], len(issue["log"])), ("pass", "closed", 2))

    def test_a_later_failure_opens_the_issue_again(self):
        self.start("B")
        self.record("A", "Temp", outcome="fail", note="off")
        self.everyone_synced("A", "B")
        self.record("A", "Temp")
        self.record("B", "Temp", outcome="fail", note="still off")
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        issue, = self.look("A")["issues"]
        self.assertEqual((self.status("A", "Temp"), issue["status"]), ("fail", "open"))

    def test_the_same_point_failed_twice_is_one_issue(self):
        self.start("B")
        self.record("A", "Temp", outcome="fail", note="one")
        self.record("B", "Temp", outcome="fail", note="two")
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        issue, = self.look("A")["issues"]
        self.assertEqual([e["note"] for e in issue["log"]], ["one", "two"])
        self.assertEqual(self.look("A")["team"]["conflicts"], [])

    def test_notes_on_one_issue_from_two_techs_are_both_kept(self):
        self.start("B")
        with self.at("A"):
            self.post("/api/job/issue/save", job=self.slug["A"], id=None, initials="A", issue={"title": "No access"})
        self.sync("A", "B")
        for who in "AB":
            issue, = self.look(who)["issues"]
            with self.at(who):
                self.post("/api/job/issue/save", job=self.slug[who], id=issue["id"], initials=who, issue={"note": f"from {who}"})
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        self.assertEqual([e["note"] for e in self.look("A")["issues"][0]["log"]], ["", "from A", "from B"])

    def test_only_one_computer_changes_the_points_list(self):
        self.start("B")
        with self.assertRaisesRegex(JobError, "A keeps the points list"):
            self.edit("B", "Temp", units="C")
        self.edit("A", "Temp", description="Zone")
        self.sync("A", "B")
        self.assertEqual(self.look("B")["points"][0]["description"], "Zone")
        self.assertEqual(self.look("B")["revision"], self.look("A")["revision"])

    def test_a_result_against_an_old_list_has_to_be_repeated(self):
        """B tests at the old address while A changes it. A cannot know, so the merge has to notice."""
        self.start("B")
        self.edit("A", "Temp", obj_type="AI", instance="9")
        self.record("B", "Temp")
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        self.assertEqual((self.status("A", "Temp"), self.status("B", "Temp")), ("retest", "retest"))
        self.record("B", "Temp")
        self.everyone_synced("A", "B")
        self.assertEqual((self.status("A", "Temp"), self.status("B", "Temp")), ("pass", "pass"))

    def test_a_retest_done_by_another_tech_clears_the_flag_for_everyone(self):
        self.start("B")
        self.record("A", "Temp")
        self.edit("A", "Temp", max="150")
        self.assertEqual(self.status("A", "Temp"), "retest")
        self.sync("A", "B")
        self.assertEqual(self.status("B", "Temp"), "retest")
        self.record("B", "Temp")
        self.assertEqual(self.status("B", "Temp"), "pass")
        self.sync("B", "A")
        self.assertEqual(self.status("A", "Temp"), "pass")
        self.edit("A", "Temp", max="100")  # flagged again after being cleared, even though it is an old range
        self.assertEqual(self.status("A", "Temp"), "retest")
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")

    def test_taking_over_the_list(self):
        self.start("B")
        with self.at("B"):
            asked = self.post("/api/job/team/list", job=self.slug["B"])
            self.assertIn("A keeps the points list", asked["confirm"])
            self.post("/api/job/team/list", job=self.slug["B"], confirm=True)
        self.edit("B", "Temp", description="B was here")
        self.sync("B", "A")
        with self.assertRaisesRegex(JobError, "B keeps the points list"):
            self.edit("A", "Temp", description="A again")
        with self.at("B"):
            self.post("/api/job/points/edit", job=self.slug["B"], id=None, fields={"controller": "V1", "name": "New"})
        self.sync("B", "A")
        self.assert_same("A", "B")

    def test_a_takeover_during_unsynced_changes_asks_which_list_to_keep(self):
        self.start("B")
        with self.at("A"):
            self.post("/api/job/points/edit", job=self.slug["A"], id=None, fields={"controller": "V1", "name": "From A"})
        with self.at("B"):
            self.post("/api/job/team/list", job=self.slug["B"], confirm=True)
            self.post("/api/job/points/edit", job=self.slug["B"], id=None, fields={"controller": "V1", "name": "From B"})
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        conflict, = self.look("A")["team"]["conflicts"]
        self.assertEqual((conflict["key"], len(conflict["versions"])), ("list", 2))
        ids = set()
        for who in "AB":
            with self.at(who):
                ids |= {p["id"] for v in job_sync._read_all(self.folder)[0] for x in v["records"]["list"] for p in x["data"]["points"] if p["name"].startswith("From")}
        self.assertEqual(len(ids), 2)  # one number never means two different points
        mine = next(v for v in conflict["versions"] if v["by"] == "A")
        with self.at("A"):
            self.post("/api/job/team/choose", job=self.slug["A"], key="list", version=mine["id"])
        self.sync("B", "A")
        self.assert_same("A", "B")
        self.assertEqual(self.look("B")["team"]["conflicts"], [])
        self.assertIn("From A", [p["name"] for p in self.look("B")["points"]])

    def design(self, who, value):
        with self.at(who):
            self.post("/api/job/balance/designs", job=self.slug[who], text=f"V1,{value},100")

    def test_two_different_settings_ask_and_the_choice_reaches_everyone(self):
        self.start("B", "C")
        self.design("A", 800)
        self.design("B", 900)
        self.everyone_synced("A", "B", "C")
        self.assert_same("A", "B", "C")
        for who in "ABC":
            conflict, = self.look(who)["team"]["conflicts"]
            self.assertEqual(conflict["title"], "Design airflow: V1")
            self.assertEqual([v["by"] for v in conflict["versions"]], ["B", "A"])
        with self.at("C"):
            self.post("/api/job/team/choose", job=self.slug["C"], key=conflict["key"], version=conflict["versions"][1]["id"])
        self.sync("A", "B")
        self.assert_same("A", "B", "C")
        self.assertEqual(self.look("B")["designs"]["V1"]["max"], 800)
        self.assertEqual([self.look(w)["team"]["conflicts"] for w in "ABC"], [[], [], []])
        with self.at("C"), self.assertRaisesRegex(JobError, "already been settled"):
            self.post("/api/job/team/choose", job=self.slug["C"], key=conflict["key"], version=conflict["versions"][1]["id"])

    def test_the_same_setting_entered_twice_does_not_ask(self):
        self.start("B")
        self.design("A", 800)
        self.design("B", 800)
        self.everyone_synced("A", "B")
        self.assertEqual(self.look("A")["team"]["conflicts"], [])

    def test_tests_and_their_runs_keep_belonging_together(self):
        self.start("B")
        step = [{"action": "ask", "question": "Is it on?"}]
        for who in "AB":
            with self.at(who):
                body = {"name": f"Test {who}", "purpose": "", "keep_going": False, "steps": step}
                made = self.post("/api/job/test/save", job=self.slug[who], test=body)
                text = self.state(self.slug[who])["tests"][-1]["text"]
                self.post("/api/job/test/mark", job=self.slug[who], test=made["id"], text=text, controller="V1", outcome="fail", note=f"by {who}", initials=who)
        self.everyone_synced("A", "B")
        self.assert_same("A", "B")
        tests = {t["name"]: next(c["last"]["initials"] for c in t["controllers"] if c["name"] == "V1") for t in self.look("A")["tests"]}
        self.assertEqual(tests, {"Test A": "A", "Test B": "B"})
        self.assertEqual({i["no"] for i in self.look("B")["issues"]}, {"A-1", "B-1"})

    def test_checklists_marks_snapshots_and_trends_travel_and_removals_too(self):
        self.start("B")
        with self.at("A"):
            job = Job(self.slug["A"])
            check = job.save_checklist({"name": "Power", "types": [], "items": [{"text": "Wired"}]})
            item = next(c for c in job.load()["checklists"] if c["id"] == check)["items"][0]["id"]
            job.save_equipment([{"name": "Pump 2", "type": "", "location": ""}, {"name": "Fan 1", "type": "", "location": ""}], keep_blank=False)
            snap = job.add_snapshot("Before", "A", 1)
            job.add_snapshot_data(snap, "V1", {"points": [{"name": "x"}], "complete": True})
            trend = job.add_trend({"label": "Night", "points": [], "initials": "A"})
            job.add_sample(trend, 0.0, [70.5])
        self.sync("A", "B")
        with self.at("B"):
            job = Job(self.slug["B"])
            self.assertEqual(job.snapshot_data(snap)["V1"]["points"], [{"name": "x"}])
            self.assertEqual(job.trend(trend)[1][0]["v"], [70.5])
            job.add_marks(check, item, ["Pump 2"], outcome="fail", note="no", initials="B")
            job.remove_recording("snapshot", snap)
        self.everyone_synced("B", "A")
        self.assert_same("A", "B")
        self.assertEqual(self.look("A")["snapshots"], [])
        with self.at("A"):
            self.assertEqual(len(Job(self.slug["A"]).load()["marks"]), 1)

    def test_a_signoff_stays_current_on_other_computers(self):
        self.start("B")
        self.record("B", "Temp")
        self.everyone_synced("A", "B")
        with self.at("A"):
            self.post("/api/job/signoff", job=self.slug["A"], name="Pat", role="Owner", initials="A", confirm=True)
        self.sync("A", "B")
        self.assertEqual([s["current"] for s in self.look("B")["signoffs"]], [True])
        self.record("B", "Damper")
        self.sync("B", "A")
        self.assertEqual([s["current"] for s in self.look("A")["signoffs"]], [False])

    def test_many_techs_in_any_order_end_up_the_same(self):
        rng = random.Random(7)
        people = ["A", "B", "C", "D", "E"]
        self.start(*people[1:])
        for _ in range(60):
            who = rng.choice(people)
            action = rng.randrange(6)
            if action < 2:
                name, controller = rng.choice([("Temp", "V1"), ("Damper", "V1"), ("Temp", "V2")])
                self.record(who, name, controller, outcome=rng.choice(["pass", "fail"]), note="n")
            elif action == 2:
                self.design(who, rng.randrange(1, 9) * 100)
            elif action == 3:
                self.edit("A", "Temp", max=str(rng.randrange(50, 200)))
            else:
                self.sync(who)
        self.everyone_synced(*people)
        self.assert_same(*people)
        for p in self.look("A")["points"]:  # nobody's work was lost
            with self.at("E"):
                self.assertTrue(p["last"] is None or p["last"]["id"] in {r["id"] for r in Job(self.slug["E"]).load()["results"]})


class FolderTests(TeamCase):
    def test_finding_and_joining(self):
        self.start()
        with self.at("B"):
            found, = self.post("/api/job/team/find", folder=str(self.shared))["jobs"]
            self.assertEqual((found["name"], found["people"], found["job"]), ("Main St Tower", ["A"], None))
            with self.assertRaisesRegex(JobError, "already used on another computer"):
                self.post("/api/job/team/join", folder=found["folder"], initials="a")
            self.assertEqual(job_store.list_jobs(), [])
            self.job(LIST)  # a job of their own with the same name is left alone
        self.join("B")
        with self.at("B"):
            self.assertEqual(self.slug["B"], "Main-St-Tower-2")
            with self.assertRaisesRegex(JobError, "already has that job"):
                self.post("/api/job/team/join", folder=str(self.folder), initials="B")
            self.assertEqual(self.post("/api/job/team/find", folder=str(self.shared))["jobs"][0]["job"], self.slug["B"])

    def test_a_damaged_or_half_downloaded_file_is_skipped_and_reported(self):
        self.start("B", "C")
        self.record("B", "Temp")
        self.record("C", "Damper")
        self.sync("B", "C")
        with self.at("B"):
            b_file = self.folder / job_sync._file_name(Job(self.slug["B"]).info()["share"]["copy"])
        good = b_file.read_bytes()
        for bad in (good[:len(good) // 2], b"", b"<html>", gzip.compress(b"[1]"), gzip.compress(b'{"app":"BACnetTools","format":1}')):
            b_file.write_bytes(bad)
            self.assertEqual(len(self.sync("A")["problems"]), 1)
        self.assertEqual(self.status("A", "Damper"), "pass")
        with self.at("B"), self.assertRaisesRegex(JobError, "own file"):
            self.sync("B")
        with self.at("D"), self.assertRaises(JobError):
            self.post("/api/job/team/join", folder=str(self.folder), initials="D")
        b_file.write_bytes(good)
        self.sync("A")
        self.assertEqual(self.status("A", "Temp"), "pass")

    def test_a_newer_format_asks_for_an_update(self):
        self.start("B")
        path = next(self.folder.glob("*.bacsync"))
        payload = json.loads(gzip.decompress(path.read_bytes()))
        (self.folder / "ffff.bacsync").write_bytes(gzip.compress(json.dumps({**payload, "format": 2}).encode()))
        self.assertIn("update this computer", self.sync("A")["problems"][0])

    def test_a_conflicted_copy_made_by_the_sync_service_does_no_harm(self):
        self.start("B")
        self.record("B", "Temp")
        self.sync("B")
        for path in list(self.folder.glob("*.bacsync")):
            shutil.copy(path, path.with_name(f"{path.stem} (conflicted copy).bacsync"))
        self.record("B", "Damper")
        self.everyone_synced("B", "A")
        self.assert_same("A", "B")
        self.assertEqual([p["who"] for p in self.look("A")["team"]["people"]], ["A", "B"])

    def test_a_missing_folder_is_explained_and_nothing_changes(self):
        self.start()
        away = self.root / "away"
        self.shared.rename(away)
        with self.assertRaisesRegex(JobError, "cannot be reached"):
            self.sync("A")
        self.record("A", "Temp")  # work goes on without it
        self.shared.mkdir()
        with self.assertRaisesRegex(JobError, "is gone"):
            self.sync("A")
        self.assertEqual(list(self.shared.iterdir()), [])
        self.sync("A", folder=str(next(away.iterdir())))
        self.assertEqual(self.status("A", "Temp"), "pass")

    def test_sharing_that_fails_leaves_an_ordinary_job(self):
        with self.at("A"):
            slug = self.job(LIST)
            with mock.patch.object(job_sync, "_write_file", side_effect=OSError("disk full")), self.assertRaises(OSError):
                self.post("/api/job/team/share", job=slug, folder=str(self.shared), initials="A")
            self.assertIsNone(self.state(slug)["team"])
            self.post("/api/job/team/share", job=slug, folder=str(self.shared), initials="A")
            self.assertTrue(self.state(slug)["team"]["leading"])

    def test_a_job_file_copied_by_hand_becomes_its_own_copy(self):
        self.start()
        self.record("A", "Temp", outcome="fail", note="x")
        with self.at("A"):
            source = Job(self.slug["A"]).path
        with self.at("Z"):
            target = job_store.jobs_dir() / source.name
            target.parent.mkdir(parents=True)
            shutil.copy(source, target)
        self.slug["Z"] = self.slug["A"]
        self.record("A", "Damper")
        self.record("Z", "Temp", "V2")
        with self.assertRaisesRegex(JobError, "Enter your initials"):
            self.sync("Z")
        self.sync("Z", initials="Z")
        self.everyone_synced("A", "Z")
        self.assert_same("A", "Z")
        self.assertEqual([self.status("A", "Damper"), self.status("A", "Temp", "V2")], ["pass", "pass"])
        self.assertEqual((self.look("A")["team"]["leading"], self.look("Z")["team"]["leading"]), (True, False))

    def test_putting_back_an_old_job_file_loses_nothing(self):
        self.start("B")
        with self.at("B"):
            path = Job(self.slug["B"]).path
            old = path.read_bytes()
        self.record("B", "Temp")
        self.design("B", 700)
        self.sync("B")
        path.write_bytes(old)
        self.record("B", "Damper")
        self.design("B", 500)
        self.everyone_synced("B", "A")
        self.assert_same("A", "B")
        self.assertEqual([self.status("A", "Temp"), self.status("A", "Damper")], ["pass", "pass"])
        self.assertEqual(len(self.look("A")["team"]["conflicts"]), 1)

    def design(self, who, value):
        TeamTests.design(self, who, value)

    def test_version_0_7_refuses_a_shared_job(self):
        self.start()
        with self.at("A"), Job(self.slug["A"])._open() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_a_backup_is_made_before_the_first_sync_of_the_day(self):
        self.start()
        self.sync("A")
        with self.at("A"):
            backups = list((job_store.jobs_dir() / "backups").iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual(len(job_store.list_jobs()), 1)

    def test_syncing_waits_for_a_running_test(self):
        self.start()
        with mock.patch.object(self.api.vav, "running", return_value=True), self.assertRaisesRegex(ValueError, "wait for the test"):
            self.sync("A")


class SiteDataTests(unittest.TestCase):
    """The check that keeps site data out of the public repository."""

    ROOT = Path(__file__).resolve().parent.parent

    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_site_data", self.ROOT / "scripts" / "check_site_data.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)

    def test_refuses_site_files_even_when_renamed(self):
        for name, data in (("jobs/Tower.bacjob", b""), ("00ff.bacsync", b""), ("Trunk.PCAP", b""), ("points.csv", b"a,b"),
                           ("notes.txt", b"SQLite format 3\x00..."), ("photo.png", gzip.compress(b"x")), ("x.txt", b"\x0a\x0d\x0d\x0a"),
                           ("page.html", b"<!doctype html>\n<title>Commissioning report - Tower</title>")):
            self.assertIsNotNone(self.check.problem(name, data, []), name)
        self.assertIsNone(self.check.problem("src/a.py", b"import csv\n", []))

    def test_private_words_are_refused_without_repeating_them(self):
        why = self.check.problem("docs/a.md", b"The Example Hall chiller", ["example hall"])
        self.assertIn(".site-words", why)
        self.assertNotIn("xample", why)
        self.assertIsNotNone(self.check.problem("Example Hall.md", b"", ["example hall"]))

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_reads_what_is_staged_and_not_the_working_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            path = Path(tmp) / "a name.txt"
            path.write_bytes(b"SQLite format 3\x00")
            (Path(tmp) / "b.txt").write_bytes(b"fine\n")
            subprocess.run(["git", "-c", "core.autocrlf=false", "add", "-f", "."], cwd=tmp, check=True)
            path.write_bytes(b"harmless")
            files = dict(self.check.tracked_files(Path(tmp)))
            self.assertEqual(files, {"a name.txt": b"SQLite format 3\x00", "b.txt": b"fine\n"})
