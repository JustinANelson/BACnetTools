"""Vendor handoff: EDE import, lists read from controllers, startup checklists and the controller inventory."""

import unittest

from bacnet_tools import device as dv
from bacnet_tools import ede, pointlist, startup
from tests.test_job_checkout import HEAD, JobCase

EDE = """# Proposal_Name;Main St
# Version_of_Reference_File;1
# Version_of_Layout;2.3
#mandatory;mandatory;mandatory;mandatory;mandatory;optional
# keyname;device obj.-instance;object-name;object-type;object-instance;description;present-value-default;min-present-value;max-present-value;settable;supports COV;hi-limit;low-limit;state-text-reference;unit-code;vendor-specific-address;notification-class
dev;1001;VAV-1;8;1001;Box one;;;;;;;;;;;
k1;1001;Zone Temp;0;1;Zone sensor;;-3.4E+38;3.4E+38;N;Y;;;;64;;
k2;1001;Damper;1;1;Damper actuator;;0;100;Y;Y;;;;98;;
k3;1001;Occupied;5;1;Occupancy;;;;Y;Y;;;2;;;
k4;1001;Schedule;17;1;Weekly;;;;;;;;;;;
k5;1002;Zone Temp;0;1;Zone sensor;;;;N;Y;;;;9999;;
k6;1002;Zone Temp;0;2;Second sensor;;;;N;Y;;;;64;;
"""


class EdeTests(unittest.TestCase):
    def convert(self, text=EDE, controllers=None):
        rows, notes = ede.ede_to_rows(pointlist.parse_table(text), controllers or {})
        cols = pointlist.guess_columns(rows)
        got = pointlist.read_points(rows, cols["header_row"], cols["mapping"])
        self.assertEqual(got["errors"], [])
        return got["points"], " ".join(notes)

    def test_types_units_and_limits_are_translated(self):
        points, notes = self.convert()
        zone, damper, occupied, other, second = points
        self.assertEqual((zone["controller"], zone["device_instance"], pointlist.format_address(zone)), ("VAV-1", 1001, "AI-1"))
        self.assertEqual((zone["units"], zone["min"], zone["max"]), ("degF", None, None))  # huge limits mean none
        self.assertEqual((damper["units"], damper["min"], damper["max"]), ("%", 0, 100))
        self.assertEqual((pointlist.format_address(occupied), occupied["units"]), ("BV-1", ""))
        self.assertEqual((other["controller"], other["units"]), ("Device 1002", ""))
        self.assertEqual(second["name"], "Zone Temp (AI-2)")
        self.assertIn("2 controller(s)", notes)
        self.assertIn("1 object(s) that are not points", notes)
        self.assertIn("9999", notes)

    def test_devices_already_in_the_job_keep_their_name(self):
        points, _ = self.convert(controllers={"Level 1 East": [1001], "VAV-1": [7]})
        self.assertEqual(points[0]["controller"], "Level 1 East")
        points, _ = self.convert(controllers={"VAV-1": [7]})
        self.assertEqual(points[0]["controller"], "VAV-1 (1001)")  # a different device has that name

    def test_ordinary_lists_are_left_alone(self):
        self.assertIsNone(ede.ede_to_rows(pointlist.parse_table(HEAD + "V1,77,Zone,AI-1,degF,0-100,1\n"), {}))
        self.assertIsNone(ede.ede_to_rows(pointlist.parse_table(
            "Controller,Device instance,Object name,Object type,Object instance\nV1,77,Zone,AI,1\n"), {}))
        self.assertIsNone(ede.ede_to_rows([], {}))

    def test_blank_columns_are_left_out(self):
        rows, _ = ede.ede_to_rows(pointlist.parse_table(
            "#keyname;device obj.-instance;object-name;object-type;object-instance;description;unit-code\nk;5;Fan;4;1;;\nk;x;Bad;4;1;;\n"), {})
        self.assertEqual(rows, [["Controller", "Device instance", "Point name", "Object type", "Instance"], ["Device 5", "5", "Fan", "BO", "1"]])


class StartupRuleTests(unittest.TestCase):
    def test_items_keep_their_id_when_reworded_or_moved(self):
        first = startup.clean_checklist({"name": " Boxes ", "types": "VAV, FCU,VAV", "items": [{"text": "A"}, {"text": "B"}, {"text": " "}]})
        self.assertEqual((first["name"], first["types"], [i["id"] for i in first["items"]]), ("Boxes", ["VAV", "FCU"], [1, 2]))
        second = startup.clean_checklist({"name": "Boxes", "items": [{"id": 2, "text": "B2"}, {"text": "C"}, {"id": 99, "text": "D"}]}, first)
        self.assertEqual([(i["id"], i["text"]) for i in second["items"]], [(2, "B2"), (3, "C"), (4, "D")])
        third = startup.clean_checklist({"name": "Boxes", "items": [{"id": 2, "text": "B2"}, {"text": "E"}]}, second)
        self.assertEqual(third["items"][1]["id"], 5)  # a removed item's id is not used again
        for bad in ({"items": [{"text": "A"}]}, {"name": "x", "items": []}, {"name": "x", "items": [{"text": "A"}, {"text": "a"}]},
                    {"name": "x", "items": [{"text": str(n)} for n in range(41)]}):
            with self.assertRaises(ValueError):
                startup.clean_checklist(bad)

    def test_pasted_equipment(self):
        self.assertEqual(startup.parse_equipment("Name,Type\nAHU-1, Air handler, Roof\n\nEF-1\n"), [
            {"name": "AHU-1", "type": "Air handler", "location": "Roof"}, {"name": "EF-1", "type": "", "location": ""}])
        with self.assertRaises(ValueError):
            startup.parse_equipment(" \n")

    def test_notes_point_out_odd_controllers(self):
        def unit(name, **d):
            return {"name": name, "device": {"online": True, "status": "operational", "vendor": "X", "model": "M", "application": "1", **d}}

        units = [unit("A", firmware="2.0"), unit("B", firmware="2.0"), unit("C", firmware="1.9"), unit("D", online=False, firmware="2.0"),
                 unit("E", status="download required"), unit("F", model="Other", firmware="7"), {"name": "G", "device": None}]
        self.assertEqual(startup.device_notes(units), [
            "Did not answer: D", "Not running normally: E (download required)", "M firmware differs: 2.0 on 3, but 1.9 on C"])
        self.assertEqual(startup.device_notes([unit("A"), unit("B")]), [])


class StartupTests(JobCase):
    TEXT = HEAD + "V1,77,Zone_Temp,AI-1,degF,0-100,1\nV2,78,Zone_Temp,AI-1,degF,0-100,1\n"

    def setUp(self):
        super().setUp()
        self.slug = self.job(self.TEXT)

    def go(self, path, **body):
        return self.post(f"/api/job/{path}", job=self.slug, **body)

    def checklist(self, **kw):
        return self.go("startup/checklist/save", checklist={"name": "Start", "items": [{"text": "Powered"}, {"text": "Loaded"}], **kw})["id"]

    def mark(self, checklist, item, outcome, *units, **kw):
        return self.go("startup/mark", checklist=checklist, item=item, outcome=outcome, units=list(units), initials="JN", **kw)

    def get(self, path):
        return self.api.get(f"/api/job/{path}", {"job": [self.slug]})[0]

    def test_marking_several_units_and_problems_raise_issues(self):
        c = self.checklist()
        self.assertIn("4 startup items not done", self.state(self.slug)["summary"]["outstanding"])
        self.mark(c, 1, "pass", "V1", "V2")
        with self.assertRaisesRegex(ValueError, "note"):
            self.mark(c, 2, "fail", "V1")
        self.mark(c, 2, "fail", "V1", note="<b>No file</b>")
        s = self.state(self.slug)
        self.assertEqual(s["marks"][f"{c}:2:V1"]["outcome"], "fail")
        self.assertEqual([(i["controller"], i["title"], i["status"]) for i in s["issues"]], [("V1", "Loaded: <b>No file</b>", "open")])
        self.assertEqual(s["summary"]["outstanding"][:2], ["1 startup item with a problem", "1 startup item not done"])
        report = self.get("report.html")
        self.assertIn("2 of 4", report)
        self.assertIn("&lt;b&gt;No file", report)
        self.assertNotIn("<b>No file", report)
        self.mark(c, 2, "pass", "V1")
        self.assertEqual(self.state(self.slug)["issues"][0]["status"], "closed")
        self.mark(c, 2, "", "V1")
        self.assertNotIn(f"{c}:2:V1", self.state(self.slug)["marks"])
        self.assertIn("V1,,,Start,Powered,Done,JN", self.get("startup.csv"))
        for bad in (lambda: self.mark(c, 9, "pass", "V1"), lambda: self.mark(c, 1, "pass", "Nope"), lambda: self.mark(c, 1, "pass"),
                    lambda: self.mark(c, 1, "maybe", "V1")):
            with self.assertRaises(ValueError):
                bad()

    def test_equipment_without_points_and_types(self):
        self.go("startup/equipment", text="v1, VAV, Level 1\nEF-1, Fan, Roof")
        c = self.checklist(types="vav")
        units = {u["name"]: u for u in self.state(self.slug)["units"]}
        self.assertEqual([(n, u["type"], u["checklists"]) for n, u in units.items()], [("V1", "VAV", [c]), ("V2", "", []), ("EF-1", "Fan", [])])
        with self.assertRaisesRegex(ValueError, "does not apply"):
            self.mark(c, 1, "pass", "EF-1")
        self.go("startup/equipment", text="V1")  # pasting only a name keeps the rest
        self.assertEqual(self.state(self.slug)["units"][0]["location"], "Level 1")
        self.go("startup/equipment", unit={"name": "V1", "type": "VAV", "location": ""})
        self.assertEqual(self.state(self.slug)["units"][0]["location"], "")
        with self.assertRaisesRegex(ValueError, "points list"):
            self.go("startup/equipment/remove", name="V1")
        self.go("startup/equipment/remove", name="EF-1")
        self.assertEqual([u["name"] for u in self.state(self.slug)["units"]], ["V1", "V2"])

    def test_editing_copying_and_removing_checklists(self):
        c = self.checklist()
        self.mark(c, 2, "pass", "V1")
        self.go("startup/checklist/save", id=c, checklist={"name": "Start", "items": [{"id": 2, "text": "Application loaded"}]})
        s = self.state(self.slug)
        self.assertEqual((s["summary"]["startup_done"], s["summary"]["startup"]), (1, 2))
        with self.assertRaisesRegex(ValueError, "already a checklist"):
            self.checklist(name="start")
        other = self.post("/api/jobs/create", name="Second")["job"]
        for expected in ((["Start"], []), ([], ["Start"])):
            r = self.post("/api/job/startup/checklist/copy", job=other, source=self.slug)
            self.assertEqual((r["copied"], r["skipped"]), expected)
        self.go("startup/checklist/remove", id=c)
        self.assertEqual((self.state(self.slug)["checklists"], self.state(self.slug)["summary"]["startup"]), ([], 0))

    def test_signoff_notices_later_startup_marks(self):
        c = self.checklist()
        self.go("signoff", name="Pat", confirm=True)
        self.assertTrue(self.state(self.slug)["signoffs"][0]["current"])
        self.mark(c, 1, "pass", "V1")
        self.assertFalse(self.state(self.slug)["signoffs"][0]["current"])

    def test_ede_import_goes_through_the_preview(self):
        slug = self.post("/api/jobs/create", name="Handoff")["job"]
        shown = self.post("/api/job/points/preview", job=slug, text=EDE)
        self.assertEqual((shown["errors"], shown["count"]), ([], 5))
        self.assertIn("EDE", shown["warnings"][0])
        self.load(slug, EDE)
        self.assertEqual([c["name"] for c in self.state(slug)["controllers"]], ["VAV-1", "Device 1002"])
        self.assertEqual(self.post("/api/job/points/preview", job=slug, text=EDE)["plan"]["changes"], [])

    def test_list_read_from_a_controller(self):
        box = dv.VirtualDevice(instance=90, name="FCU-9")
        where = {"ip": "127.0.0.1", "port": self.fake(box).port, "instance": 90}
        got = self.go("controllers/add", io_only=True, **where)
        s = self.state(self.slug)
        own = [p for p in s["points"] if p["controller"] == "FCU-9"]
        self.assertEqual((got["controller"], got["points"]), ("FCU-9", len(own)))
        self.assertTrue(own and not {p["obj_type"] for p in own} & {"AV", "BV", "MSV"})
        self.assertEqual(s["controllers"][-1]["binding"]["device_instance"], 90)
        self.assertEqual(len(s["points"]), len(own) + 2)  # the others are left alone
        with self.assertRaisesRegex(ValueError, "already in the list as FCU-9"):
            self.go("controllers/add", **where)
        # Another device with the same name gets its instance added
        twin = self.fake(dv.VirtualDevice(instance=91, name="FCU-9"))
        self.assertEqual(self.go("controllers/add", ip="127.0.0.1", port=twin.port, instance=91)["controller"], "FCU-9 (91)")

    def test_controller_inventory(self):
        box = dv.VirtualDevice(instance=77, firmware="2.1")
        fake = self.fake(box)
        with self.assertRaisesRegex(ValueError, "not been found"):
            self.go("controllers/check", controller="V1")
        self.go("controllers/bind", controller="V1", ip="127.0.0.1", port=fake.port)
        d = self.go("controllers/check", controller="V1")["device"]
        self.assertEqual((d["online"], d["firmware"], d["status"], d["vendor"]), (True, "2.1", "operational", "BACnetTools"))
        box.instance = 5  # something else answers at that address now
        d = self.go("controllers/check", controller="V1")["device"]
        self.assertEqual((d["online"], d["firmware"]), (False, "2.1"))
        self.assertEqual(self.state(self.slug)["device_notes"], ["Did not answer: V1"])
        self.assertIn("V1,77,no", self.get("devices.csv"))
        self.assertIn("did not answer", self.get("report.html"))


if __name__ == "__main__":
    unittest.main()
