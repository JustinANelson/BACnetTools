"""Point checkout for the Job screen: job files, live reads and tracked commands (I/O adapter).

`JobApi` serves the `/api/job*` paths of `web.py`. Commands use priority 8 and go
through the workbench's override ledger, so Release All covers them too.
"""

from __future__ import annotations

import contextlib
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor

from .balance import (
    FORMULAS,
    ROLES,
    TARGETS,
    balance_csv,
    clean_design,
    clean_hold,
    clean_setup,
    flow_rows,
    parse_designs,
    show_flow,
)
from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import (
    discover_with_meta,
    inspect_object,
    read_property,
    read_property_multiple,
    snapshot_controller,
    walk_device,
    write_property,
)
from .bip.foreign import parse_bbmd
from .boxes import TAGS, box_rows, clean_generic, clean_tags, generic_points, llm_prompt, name_rows, read_llm_reply
from .boxes import commands as box_commands
from .cxreport import (
    DETAILS,
    SECTIONS,
    clean_details,
    clean_signoff,
    fingerprint,
    render_job_report,
    signoff_text,
    summary,
)
from .device import (
    OBJ_DEVICE,
    PROP_APPLICATION_SOFTWARE_VERSION,
    PROP_DESCRIPTION,
    PROP_FIRMWARE_REVISION,
    PROP_MODEL_NAME,
    PROP_OBJECT_IDENTIFIER,
    PROP_PRESENT_VALUE,
    PROP_STATUS_FLAGS,
    PROP_SYSTEM_STATUS,
    PROP_VENDOR_NAME,
)
from .ede import ede_to_rows
from .functest import (
    ACTIONS,
    CHECKS,
    basis,
    clean_test,
    describe_step,
    resolve,
    run_status,
    runs_csv,
    starter_tests,
    tests_csv,
)
from .functest_runner import TestRunner
from .group_runner import GroupHold
from .issues import STATUSES, issues_csv
from .job_store import Job, JobError, create_job, list_jobs
from .job_sync import choose, find_shared, join_job, share_job, suggest_folders, sync_job, take_list, team_status
from .ledger import hold_minutes, slot_key
from .pointlist import (
    COLUMNS,
    COMMAND_TYPES,
    MAX_INSTANCE,
    TYPE_CODES,
    check_reading,
    compare_with_device,
    controller_instances,
    copy_controller,
    format_address,
    guess_columns,
    history_csv,
    parse_table,
    plan_revision,
    point_status,
    points_csv,
    progress,
    read_points,
    results_csv,
    template_csv,
    validate_edit,
)
from .recorder import SnapshotTaker, TrendRecorder
from .release_timer import seconds_left
from .restart import clean_password
from .restart import warning as restart_warning
from .restart_runner import Restarter
from .snapshot import compare_job_snapshots
from .startup import OUTCOMES as MARKS
from .startup import (
    SYSTEM_STATUS,
    applies,
    cells,
    device_notes,
    devices_csv,
    equipment_rows,
    latest_marks,
    parse_equipment,
    points_from_device,
    starter_checklists,
    startup_csv,
)
from .trend import clean_trend, clean_value, trend_csv, trend_html
from .vav_runner import VavTester
from .vavtest import LIMITS as VAV_LIMITS
from .vavtest import PARTS as VAV_PARTS
from .vavtest import basis as vav_basis
from .vavtest import clean_settings as clean_vav_settings
from .vavtest import counted as counted_vav
from .vavtest import problem as vav_problem
from .vavtest import uses_celsius, vav_csv, vav_rows

PRIORITY = 8
WILDCARD_INSTANCE = 4194303
OUTCOMES = ("pass", "fail", "na")
CSV_TYPE = "text/csv; charset=utf-8"


class NeedsConfirm(Exception):
    """The request is allowed, but only once the tech has agreed to what it will do."""


def _ledger_dadr(dadr_hex: str) -> str:
    """Station address as the ledger and web API read it: one octet is decimal, more is hex pairs."""
    raw = bytes.fromhex(dadr_hex or "")
    return str(raw[0]) if len(raw) == 1 else raw.hex(":")


class JobApi:
    def __init__(self, mgr) -> None:
        self.mgr = mgr
        self.runner = TestRunner(self)
        self.group = GroupHold(self)
        self.vav = VavTester(self)
        self.snapshots = SnapshotTaker(self)
        self.trends = TrendRecorder(self)
        self.restarts = Restarter(self)
        self._syncing = threading.Lock()

    def close(self) -> None:
        """Stop running tests and group commands, and wait while they release their points."""
        workers = (self.runner, self.group, self.vav)
        for worker in workers:
            worker.stop()
        for worker in workers:
            if worker.running():
                worker.stop(wait=30)

    def shutdown(self) -> None:
        """The server is closing: give control back first, then finish the recordings."""
        self.close()
        for worker in (self.snapshots, self.trends, self.restarts):
            worker.stop()
        for worker in (self.snapshots, self.trends, self.restarts):
            worker.stop(wait=5)

    # --- GET ---

    def get(self, path: str, q: dict) -> tuple[object, str | None]:
        """Return `(payload, download name)`; the name is None for JSON."""
        if path == "/api/jobs":
            return {"jobs": list_jobs()}, None
        if path == "/api/job/template.csv":
            return template_csv(), "points-template.csv"
        if path == "/api/job/test/status":
            return self.runner.status(), None
        if path == "/api/job/group/status":
            return self.group.status(), None
        if path == "/api/job/vav/status":
            return self.vav.status(), None
        if path == "/api/job/restart/status":
            return self.restarts.status(), None
        if path == "/api/job/recording":
            return {"snapshot": self.snapshots.status(), "trend": self.trends.status()}, None
        job = Job(q.get("job", [""])[0])
        if path == "/api/job":
            return self.state(job), None
        if path == "/api/job/snapshot/compare":
            return self._compare_snapshots(job, int(q["before"][0]), int(q["after"][0])), None
        if path in ("/api/job/trend", "/api/job/trend.csv"):
            head, samples = job.trend(int(q["trend"][0]))
            if path.endswith(".csv"):
                return trend_csv(head, samples), f"{job.path.stem}-trend-{head['id']}.csv"
            every_nth = len(samples) // 1000 + 1  # the charts use every reading; these are for reading values off them
            return {"trend": head, "count": len(samples), "html": trend_html(head, samples), "samples": samples[::every_nth]}, None
        state = job.load()
        if path == "/api/job/report.html":
            return self._report(job, state), f"{job.path.stem}-report.html"
        if path == "/api/job/issues.csv":
            return issues_csv(state["issues"]), f"{job.path.stem}-issues.csv"
        if path == "/api/job/test/run":
            run = next((r for r in state["runs"] if str(r["id"]) == q.get("run", [""])[0]), None)
            if run is None:
                raise JobError("run not found")
            return {"run": run}, None
        points = self._with_status(state)
        slug = job.path.stem
        if path == "/api/job/startup.csv":
            return startup_csv(self._startup(state, points)[1]), f"{slug}-startup.csv"
        if path == "/api/job/balance.csv":
            return balance_csv(self._flows(state, points)), f"{slug}-balancing.csv"
        if path == "/api/job/vav.csv":
            return vav_csv(self._vav_rows(state, points)), f"{slug}-vav-tests.csv"
        if path == "/api/job/devices.csv":
            return devices_csv(self._startup(state, points)[0]), f"{slug}-controllers.csv"
        if path == "/api/job/points.csv":
            return points_csv(points), f"{slug}-points.csv"
        if path == "/api/job/results.csv":
            return results_csv(points, state["results"]), f"{slug}-results.csv"
        if path == "/api/job/history.csv":
            return history_csv(state["results"]), f"{slug}-history.csv"
        if path == "/api/job/tests.csv":
            return tests_csv([
                {"test": t["name"], "controller": c["name"], "status": c["status"], **(c["last"] or {})}
                for t in self._tests(state, points) for c in t["controllers"] if c["last"] or not c["problems"]
            ]), f"{slug}-tests.csv"
        if path == "/api/job/runs.csv":
            return runs_csv(state["runs"]), f"{slug}-test-history.csv"
        raise LookupError(path)

    @staticmethod
    def _tests(state: dict, points: list[dict]) -> list[dict]:
        """Every test with its status on each controller."""
        by_controller: dict[str, list[dict]] = {}
        for p in points:
            by_controller.setdefault(p["controller"], []).append(p)
        last = {(r["test_id"], r["controller"]): r for r in state["runs"]}
        out = []
        for t in state["tests"]:
            if not t.get("active", True):
                continue
            rows = []
            for name, own in by_controller.items():
                found, problems = resolve(t, name, own)
                run = last.get((t["id"], name))
                rows.append({
                    "name": name, "problems": problems, "status": run_status(run, basis(t, found)),
                    "last": {**{k: run[k] for k in ("id", "outcome", "initials", "ts", "detail")}, "manual": bool(run.get("manual"))} if run else None,
                })
            out.append({
                **{k: t[k] for k in ("id", "name", "purpose", "keep_going", "steps")},
                "text": [describe_step(s) for s in t["steps"]], "controllers": rows,
            })
        return out

    @staticmethod
    def _startup(state: dict, points: list[dict]) -> tuple[list[dict], list[dict]]:
        """Every unit on the job, and every checklist item that applies to one."""
        meta = state["meta"]
        units = equipment_rows(list(controller_instances(points)), meta.get("equipment", {}), state["marks"], meta.get("devices", {}))
        return units, cells([c for c in state["checklists"] if c["active"]], units, latest_marks(state["marks"]))

    @staticmethod
    def _box_rows(meta: dict, points: list[dict]) -> list[dict]:
        return box_rows(meta.get("tags", {}), points, meta.get("generic"))

    @staticmethod
    def _vav_rows(state: dict, points: list[dict]) -> list[dict]:
        return vav_rows(JobApi._box_rows(state["meta"], points), state["vavtests"])

    @staticmethod
    def _boxes(meta: dict, points: list[dict]) -> dict:
        """The generic points, which point each one is on every box, and every point name for checking the matches."""
        rows = [{"name": b["name"], "points": {r: {"id": p["id"], "units": p.get("units") or ""} for r, p in b["points"].items()}}
                for b in JobApi._box_rows(meta, points)]
        generic = generic_points(meta.get("generic", {}))
        return {"titles": {r: title for r, (title, _tags) in generic.items() if r != "factor"}, "commands": box_commands(generic),
                "tags": generic, "built_in": list(TAGS), "rows": rows, "names": JobApi._names(meta, points)}

    @staticmethod
    def _names(meta: dict, points: list[dict]) -> list[dict]:
        return name_rows(meta.get("tags", {}), points, meta.get("generic"))

    @staticmethod
    def _flows(state: dict, points: list[dict]) -> list[dict]:
        return flow_rows(list(controller_instances(points)), state["meta"].get("designs", {}), state["flows"])

    @staticmethod
    def _with_status(state: dict) -> list[dict]:
        last = {r["point_id"]: r for r in state["results"]}
        return [
            {**p, "address": format_address(p), "last": last.get(p["id"]), "status": point_status(p, last.get(p["id"]))}
            for p in state["points"] if p.get("active", True)
        ]

    def state(self, job: Job) -> dict:
        state = job.load()
        points = self._with_status(state)
        controllers = []
        for name, ids in controller_instances(points).items():
            bound = self._current_binding(state["meta"], name, ids)
            controllers.append({"name": name, "device_instance": ids[0] if ids else None, "binding": bound})
        tests = self._tests(state, points)
        units, startup = self._startup(state, points)
        checklists = [c for c in state["checklists"] if c["active"]]
        flows = self._flows(state, points)
        vav = self._vav_rows(state, points)
        current = fingerprint(points, tests, state["issues"], startup, flows, counted_vav(vav))
        return {
            "job": job.path.stem, "name": state["meta"]["name"], "path": str(job.path),
            "revision": state["meta"]["revision"], "points": points, "controllers": controllers, "team": team_status(job),
            "progress": progress(points), "command_types": sorted(COMMAND_TYPES),
            "revisions": [{**r, "changes": r["changes"][:200]} for r in state["revisions"][:20]],
            "issues": state["issues"], "issue_statuses": STATUSES, "snapshots": state["snapshots"], "trends": state["trends"],
            "report": clean_details(state["meta"].get("report") or {}), "report_details": DETAILS, "report_sections": SECTIONS,
            "summary": self._summary(state, points, tests),
            "signoffs": [{**s, "current": s["fingerprint"] == current} for s in state["signoffs"] if not s["withdrawn"]],
            "checklists": checklists, "checklist_starters": starter_checklists(), "mark_words": MARKS,
            "units": [{**u, "checklists": [c["id"] for c in checklists if applies(c, u)]} for u in units],
            "marks": latest_marks(state["marks"]), "device_notes": device_notes(units),
            "boxes": self._boxes(state["meta"], points),
            "vav": {"rows": vav, "parts": VAV_PARTS, "limits": VAV_LIMITS, "settings": self._vav_settings(state["meta"], points)},
            "flows": flows, "designs": state["meta"].get("designs", {}),
            "balance_setup": clean_setup(state["meta"].get("balance_setup", {})),
            "balance_words": {"targets": TARGETS, "roles": ROLES, "formulas": FORMULAS},
            "tests": tests, "test_starters": starter_tests(),
            "test_actions": ACTIONS, "test_checks": {k: {"title": title, "values": n} for k, (title, n) in CHECKS.items()},
        }

    @staticmethod
    def _current_binding(meta: dict, name: str, ids: list[int]) -> dict | None:
        """Where a controller was found, unless the list now says it is a different device."""
        bound = meta["controllers"].get(name)
        return None if bound and ids and bound["device_instance"] not in ids else bound

    # --- POST ---

    def post(self, path: str, body: dict) -> dict:
        handler = {
            "/api/jobs/create": self._create,
            "/api/job/points/preview": self._preview,
            "/api/job/points/apply": self._apply,
            "/api/job/points/edit": self._edit,
            "/api/job/points/remove": self._remove,
            "/api/job/points/copy": self._copy,
            "/api/job/controllers/find": self._find,
            "/api/job/controllers/bind": self._bind,
            "/api/job/controllers/compare": self._compare,
            "/api/job/controllers/add": self._controller_add,
            "/api/job/controllers/check": self._controller_check,
            "/api/job/controllers/restart": self._controller_restart,
            "/api/job/startup/checklist/save": self._checklist_save,
            "/api/job/startup/checklist/remove": self._checklist_remove,
            "/api/job/startup/checklist/copy": self._checklist_copy,
            "/api/job/startup/equipment": self._equipment_save,
            "/api/job/startup/equipment/remove": self._equipment_remove,
            "/api/job/startup/mark": self._mark,
            "/api/job/point/read": self._read,
            "/api/job/point/command": self._command,
            "/api/job/point/release": self._release,
            "/api/job/result": self._result,
            "/api/job/test/save": self._test_save,
            "/api/job/test/remove": self._test_remove,
            "/api/job/test/copy": self._test_copy,
            "/api/job/test/start": self._test_start,
            "/api/job/test/stop": self._test_stop,
            "/api/job/test/answer": self._test_answer,
            "/api/job/test/mark": self._test_mark,
            "/api/job/balance/setup": self._balance_setup,
            "/api/job/balance/designs": self._balance_designs,
            "/api/job/balance/read": self._balance_read,
            "/api/job/balance/record": self._balance_record,
            "/api/job/group/start": self._group_start,
            "/api/job/group/stop": self._group_stop,
            "/api/job/group/release": self._group_release,
            "/api/job/tags": self._tags_save,
            "/api/job/tags/generic": self._generic_save,
            "/api/job/tags/ask": self._tags_ask,
            "/api/job/tags/reply": self._tags_reply,
            "/api/job/group/read": self._group_read,
            "/api/job/vav/start": self._vav_start,
            "/api/job/vav/stop": self._vav_stop,
            "/api/job/vav/mark": self._vav_mark,
            "/api/job/issue/save": self._issue_save,
            "/api/job/snapshot/start": self._snapshot_start,
            "/api/job/snapshot/stop": self._snapshot_stop,
            "/api/job/trend/start": self._trend_start,
            "/api/job/trend/stop": self._trend_stop,
            "/api/job/recording/remove": self._recording_remove,
            "/api/job/report/save": self._report_save,
            "/api/job/signoff": self._signoff,
            "/api/job/signoff/withdraw": self._signoff_withdraw,
            "/api/job/team/folders": self._team_folders,
            "/api/job/team/find": self._team_find,
            "/api/job/team/share": self._team_share,
            "/api/job/team/join": self._team_join,
            "/api/job/team/sync": self._team_sync,
            "/api/job/team/list": self._team_list,
            "/api/job/team/choose": self._team_choose,
        }.get(path)
        if handler is None:
            raise LookupError(path)
        try:
            return {"ok": True, **handler(body)}
        except NeedsConfirm as exc:
            return {"ok": False, "confirm": str(exc)}

    @staticmethod
    def _create(body: dict) -> dict:
        return {"job": create_job(body.get("name") or "").path.stem}

    # Points list

    @staticmethod
    def _list_rows(job: Job, body: dict) -> tuple[list[list[str]], list[str]]:
        """The rows of a pasted list. An EDE file from a vendor tool is turned into one, with notes on what was left out."""
        rows = parse_table(str(body.get("text") or ""))
        ede = ede_to_rows(rows, controller_instances([p for p in job.load()["points"] if p.get("active", True)]))
        return ede or (rows, [])

    @staticmethod
    def _import_plan(job: Job, body: dict):
        rows, notes = JobApi._list_rows(job, body)
        cols = guess_columns(rows, {} if notes else job.info()["columns"])
        if body.get("header_row") is not None:
            cols["header_row"] = int(body["header_row"])
            cols["headers"] = rows[cols["header_row"]] if 0 <= cols["header_row"] < len(rows) else []
        if body.get("mapping") is not None:
            cols["mapping"] = {f: int(c) for f, c in body["mapping"].items() if f in COLUMNS and c not in (None, "")}
        parsed = read_points(rows, cols["header_row"], cols["mapping"], str(body.get("controller") or ""))
        parsed["warnings"][:0] = notes
        cols["ede"] = bool(notes)

        def make_plan(existing, tested):
            return plan_revision(
                existing, parsed["points"], tested,
                remove_unlisted_controllers=bool(body.get("remove_unlisted_controllers")),
                retest_renamed=bool(body.get("retest_renamed")),
            )

        return cols, parsed, make_plan

    def _preview(self, body: dict) -> dict:
        job = Job(body["job"])
        rows, _notes = self._list_rows(job, body)
        if not any(any(r) for r in rows):
            raise ValueError("the list is empty")
        fields = [{"field": f, "title": title} for f, (title, _others) in COLUMNS.items() if f != "id"]
        try:
            cols, parsed, make_plan = self._import_plan(job, body)
        except ValueError as exc:  # the tech has to choose the columns
            cols = guess_columns(rows, job.info()["columns"])
            return {**cols, "fields": fields, "sample": rows[:8], "errors": [str(exc)], "warnings": [], "plan": None}
        plan = job.plan(make_plan)
        return {
            **cols, "fields": fields, "sample": rows[:8], "errors": parsed["errors"], "warnings": parsed["warnings"],
            "count": len(parsed["points"]),
            "plan": {k: plan[k] for k in ("changes", "counts", "kept_controllers", "revision")},
        }

    def _apply(self, body: dict) -> dict:
        job = Job(body["job"])
        cols, parsed, make_plan = self._import_plan(job, body)
        if parsed["errors"]:
            raise ValueError("fix the rows with errors first, so their points are not removed by mistake")
        if not parsed["points"]:
            raise ValueError("no points found in the list")
        columns = None if cols["ede"] else {f: cols["headers"][c] for f, c in cols["mapping"].items() if c < len(cols["headers"]) and cols["headers"][c]}
        plan = job.revise(make_plan, str(body.get("label") or "Imported list"), base_revision=int(body["revision"]), columns=columns)
        return {"counts": plan["counts"], "revision": plan["revision"]}

    def _edit(self, body: dict) -> dict:
        """Change one point, or add one if there is no `id`."""
        job, point_id = Job(body["job"]), body.get("id")
        given = dict(body["fields"])

        def make_plan(existing, tested):
            current = [p for p in existing if p.get("active", True)]
            old = next((p for p in current if p["id"] == point_id), None)
            if point_id and old is None:
                raise JobError("that point is no longer in the list")
            base = {f: (old or {}).get(f) for f in COLUMNS if f not in ("id", "address", "range")}
            new = validate_edit({**base, **given})
            same = [p for p in current if p is not old and p["controller"].casefold() == new["controller"].casefold()]
            if any(p["name"].casefold() == new["name"].casefold() for p in same):
                raise JobError(f"{new['controller']} already has a point named {new['name']}")
            # Pass the other points through unchanged, so only this one can differ
            return plan_revision(existing, [{**new, "id": point_id} if p is old else p for p in current] +
                                 ([] if old else [new]), tested)

        plan = job.revise(make_plan, f"{'Edited' if point_id else 'Added'} {given.get('name') or 'a point'}")
        return {"counts": plan["counts"], "revision": plan["revision"], "retest": any(c["retest"] for c in plan["changes"])}

    def _remove(self, body: dict) -> dict:
        job, ids = Job(body["job"]), {str(i) for i in body["ids"]}

        def make_plan(existing, tested):
            current = [p for p in existing if p.get("active", True)]
            return plan_revision(existing, [p for p in current if p["id"] not in ids], tested, remove_unlisted_controllers=True)

        plan = job.revise(make_plan, f"Removed {len(ids)} point(s)")
        return {"counts": plan["counts"], "revision": plan["revision"]}

    def _copy(self, body: dict) -> dict:
        """Copy a controller's points. `targets` has one controller per line, as `name` or `name, device instance`."""
        job, targets = Job(body["job"]), []
        for line in str(body.get("targets") or "").splitlines():
            if not line.strip():
                continue
            name, _, inst = line.replace("\t", ",").partition(",")
            if inst.strip() and not (inst.strip().isdigit() and int(inst) <= MAX_INSTANCE):
                raise ValueError(f"{line.strip()!r}: the device instance must be a whole number")
            targets.append((name, int(inst) if inst.strip() else None))
        if not targets:
            raise ValueError("enter at least one new controller")
        source = str(body["source"])
        plan = job.revise(
            lambda existing, tested: plan_revision(existing, copy_controller(existing, source, targets), tested),
            f"Copied {source} to {len(targets)} controller(s)",
        )
        return {"counts": plan["counts"], "revision": plan["revision"]}

    # Controllers

    def _find(self, body: dict) -> dict:
        """Search the network and link each controller whose device instance answers."""
        job = Job(body["job"])
        port = int(body.get("port") or DEFAULT_BIP_PORT)
        try:
            devices, _fallback = discover_with_meta(
                bind_ip=str(body.get("bind") or "0.0.0.0"),
                broadcast_ip=str(body.get("broadcast") or "255.255.255.255"),
                port=port,
                target_port=int(body.get("target_port") or DEFAULT_BIP_PORT),
                timeout=float(body.get("timeout") or 3.0), bbmd=parse_bbmd(body.get("bbmd")),
            )
        except PermissionError as exc:  # Windows: another program holds the port
            raise ValueError(f"another program is using UDP port {port}. Close other BACnet tools and try again") from exc
        by_instance: dict[int, list[dict]] = {}
        for d in devices:
            by_instance.setdefault(d["instance"], []).append(d)
        linked, duplicates = [], []
        for c in self.state(job)["controllers"]:
            hits = by_instance.get(c["device_instance"], [])
            if len(hits) == 1:
                job.set_controller(c["name"], self._binding(hits[0]))
                linked.append(c["name"])
            elif hits:  # two devices share an instance, so linking either could command the wrong one
                duplicates.append({"name": c["name"], "addresses": [f"{d['ip']}:{d['port']}" for d in hits]})
        return {"devices": devices, "linked": linked, "duplicates": duplicates}

    @staticmethod
    def _binding(d: dict) -> dict:
        return {
            "ip": d["ip"], "port": int(d["port"]), "device_instance": int(d["instance"]),
            "dnet": d.get("snet"), "dadr": d.get("sadr") or "",
        }

    def _bind(self, body: dict) -> dict:
        """Link a controller to an address, after checking which device answers there."""
        job, name = Job(body["job"]), str(body["controller"])
        state = self.state(job)
        ctrl = next((c for c in state["controllers"] if c["name"] == name), None)
        if ctrl is None:
            raise JobError(f"{name} is not in the points list")
        dnet = body.get("snet")
        dadr = bytes.fromhex(str(body.get("sadr") or ""))
        ip, port = str(body["ip"]).strip(), int(body.get("port") or DEFAULT_BIP_PORT)
        expected = ctrl["device_instance"]
        found = None
        for inst in (WILDCARD_INSTANCE, expected if expected is not None else body.get("instance")):
            if inst is None:
                continue
            res = read_property(ip, OBJ_DEVICE, int(inst), PROP_OBJECT_IDENTIFIER, target_port=port, dnet=dnet, dadr=dadr)
            if res.get("ok") and isinstance(res.get("value"), tuple) and res["value"][0] == OBJ_DEVICE:
                found = int(res["value"][1])
                break
        if found is None:
            if expected is not None:
                raise ValueError(f"the device at {ip} did not answer as device {expected}, the instance in the list for {name}")
            raise ValueError(f"the device at {ip} did not say which device instance it is. Add it to the points list, then try again")
        if expected is not None and found != expected:
            raise ValueError(f"the device at {ip} is instance {found}, but the list has {expected} for {name}")
        other = next((c["name"] for c in state["controllers"]
                      if c["name"] != name and c["binding"] and c["binding"]["device_instance"] == found), None)
        if other:
            raise ValueError(f"device {found} is already linked to {other}")
        binding = self._binding({"ip": ip, "port": port, "instance": found, "snet": dnet, "sadr": dadr.hex()})
        job.set_controller(name, binding)
        return {"binding": binding}

    def _compare(self, body: dict) -> dict:
        job, name = Job(body["job"]), str(body["controller"])
        points = [p for p in self.state(job)["points"] if p["controller"] == name]
        where = self._where(job, name)
        walked = walk_device(where["ip"], device_instance=where["device_instance"], **self._link(where))
        return {"controller": name, **compare_with_device(points, walked)}

    def _controller_add(self, body: dict) -> dict:
        """Add a controller found on the network, with a points list read from the controller itself."""
        job, instance = Job(body["job"]), int(body["instance"])
        binding = self._binding({**body, "port": body.get("port") or DEFAULT_BIP_PORT})

        def check_new(points: list[dict]) -> None:
            for name, ids in controller_instances(points).items():
                if instance in ids:
                    raise JobError(f"device {instance} is already in the list as {name}")

        check_new([p for p in job.load()["points"] if p.get("active", True)])
        walked = walk_device(binding["ip"], device_instance=instance, **self._link(binding))
        name = " ".join(str(walked["name"] or "").split()) or f"Device {instance}"
        points = points_from_device(name, instance, walked["objects"], io_only=bool(body.get("io_only")))
        if not points:
            raise ValueError(f"no points could be read from {name}")
        if not walked["complete"] and not body.get("confirm"):
            raise NeedsConfirm(f"{name} was only partly read: {'; '.join(walked['warnings'])}. Add the {len(points)} points that were read?")

        def make_plan(existing, tested):
            current = [p for p in existing if p.get("active", True)]
            check_new(current)
            same = {n.casefold(): ids for n, ids in controller_instances(current).items()}.get(name.casefold())
            if same == []:
                raise JobError(f"{name} is already in the list without a device instance. Link it by hand instead")
            new = f"{name} ({instance})" if same else name
            return plan_revision(existing, [{**p, "controller": new} for p in points], tested)

        plan = job.revise(make_plan, f"Read {name} from the network")
        added = next(p["controller"] for p in plan["points"] if p.get("active", True) and p["device_instance"] == instance)
        job.set_controller(added, binding)
        return {"controller": added, "points": len(points)}

    def _controller_check(self, body: dict) -> dict:
        """Read what a controller says about itself, and note whether it answers at all."""
        job, name = Job(body["job"]), str(body["controller"])
        where = self._where(job, name)
        device: dict = {"instance": where["device_instance"], "online": False}
        with contextlib.suppress(ValueError, OSError):
            self._verify_identity({"controller": name}, where)
            device["online"] = True
        if device["online"]:
            for field, prop in (("vendor", PROP_VENDOR_NAME), ("model", PROP_MODEL_NAME), ("firmware", PROP_FIRMWARE_REVISION),
                                ("application", PROP_APPLICATION_SOFTWARE_VERSION), ("description", PROP_DESCRIPTION),
                                ("status", PROP_SYSTEM_STATUS)):
                res = read_property(where["ip"], OBJ_DEVICE, where["device_instance"], prop, **self._link(where))
                value = res.get("value") if res.get("ok") else None
                if field == "status" and isinstance(value, int):
                    value = SYSTEM_STATUS[value] if value < len(SYSTEM_STATUS) else f"status {value}"
                device[field] = " ".join(str("" if value is None else value).split())[:200]
        return {"device": job.set_device(name, device)}

    def _controller_restart(self, body: dict) -> dict:
        """Restart one controller. `password` in the answer means it wants one, or a different one."""
        if self.mgr.read_only:
            raise PermissionError("server is in Read-Only Safe Mode")
        job, name = Job(body["job"]), str(body["controller"])
        where, password = self._where(job, name), clean_password(body.get("password"))
        if any(w.running() for w in (self.runner, self.group, self.vav, self.snapshots)):
            raise ValueError("wait for the test, snapshot or group command to finish first")
        if self.restarts.running():  # before asking the controller anything, because it may not answer for a while
            raise ValueError(self.restarts.busy)
        if not body.get("confirm"):
            raise NeedsConfirm(restart_warning(name, self._overrides_on(where)))
        self._verify_identity({"controller": name}, where)
        return self.restarts.restart(job.path.stem, name, where, password)

    def _overrides_on(self, where: dict) -> int:
        """How many overrides made here are still active on a controller."""
        point = {"obj_type": 0, "instance": 0, "prop_id": PROP_PRESENT_VALUE, "priority": PRIORITY}
        here = {"transport": "ip", "target": where["ip"], "port": where["port"], "dnet": where["dnet"], "dadr": _ledger_dadr(where["dadr"])}
        key = slot_key(**here, **point)
        return sum(slot_key(**{f: e[f] for f in here}, **point) == key for e in self.mgr.ledger.active())

    # Startup

    @staticmethod
    def _checklist_save(body: dict) -> dict:
        checklist_id = body.get("id")
        return {"id": Job(body["job"]).save_checklist(dict(body["checklist"]), int(checklist_id) if checklist_id is not None else None)}

    @staticmethod
    def _checklist_remove(body: dict) -> dict:
        Job(body["job"]).remove_checklist(int(body["id"]))
        return {}

    @staticmethod
    def _checklist_copy(body: dict) -> dict:
        """Copy checklists from another job. One whose name is already used here is left alone."""
        job, source = Job(body["job"]), Job(body["source"])
        have = {c["name"].casefold() for c in job.load()["checklists"] if c["active"]}
        copied, skipped = [], []
        for c in source.load()["checklists"]:
            if c["active"] and c["name"].casefold() in have:
                skipped.append(c["name"])
            elif c["active"]:
                job.save_checklist(c)
                copied.append(c["name"])
        return {"copied": copied, "skipped": skipped}

    @staticmethod
    def _equipment_save(body: dict) -> dict:
        """Add pasted equipment, or change one unit when `unit` is given."""
        job, unit = Job(body["job"]), body.get("unit")
        if unit is None:
            units = parse_equipment(str(body.get("text") or ""))
        else:
            units = [{"name": str(unit["name"]), **{f: " ".join(str(unit.get(f) or "").split())[:100] for f in ("type", "location")}}]
        job.save_equipment(units, keep_blank=unit is None)
        return {"count": len(units)}

    def _equipment_remove(self, body: dict) -> dict:
        job, name = Job(body["job"]), str(body["name"])
        unit = next((u for u in self.state(job)["units"] if u["name"] == name), None)
        if unit is None:
            raise JobError(f"{name} is no longer in the job")
        if unit["listed"]:
            raise ValueError(f"{name} is in the points list, so remove its points there instead")
        job.remove_equipment(name)
        return {}

    def _mark(self, body: dict) -> dict:
        job, outcome, initials = Job(body["job"]), str(body.get("outcome")), self._initials(body)
        note = str(body.get("note") or "").strip()[:1000]
        if outcome not in MARKS:
            raise ValueError("choose done, problem or not applicable")
        if outcome == "fail" and not note:
            raise ValueError("add a note saying what the problem is")
        checklist, units = int(body["checklist"]), list(dict.fromkeys(str(n) for n in body["units"]))
        fits = {u["name"] for u in self.state(job)["units"] if checklist in u["checklists"]}
        wrong = next((n for n in units if n not in fits), None)
        if wrong is not None:
            raise JobError(f"that checklist does not apply to {wrong}")
        if not units:
            raise ValueError("choose at least one piece of equipment")
        job.add_marks(checklist, int(body["item"]), units, outcome=outcome, note=note, initials=initials)
        return {"count": len(units)}

    # Checkout

    def _where(self, job: Job, controller: str) -> dict:
        ctrl = next((c for c in self.state(job)["controllers"] if c["name"] == controller), None)
        if ctrl is None or ctrl["binding"] is None:
            raise ValueError(f"{controller} has not been found on the network yet")
        return ctrl["binding"]

    @staticmethod
    def _link(where: dict) -> dict:
        return {"target_port": where["port"], "dnet": where["dnet"], "dadr": bytes.fromhex(where["dadr"])}

    def _target(self, body: dict) -> tuple[dict, dict]:
        job = Job(body["job"])
        point = job.point(body["point"])
        if not format_address(point):
            raise ValueError(f"{point['name']} has no BACnet address in the list")
        shown = body.get("address")
        if shown is not None and shown != format_address(point):
            raise JobError(f"{point['name']} is now {format_address(point)}, so check it again")
        return point, self._where(job, point["controller"])

    def inspect_point(self, point: dict, where: dict) -> dict:
        obj = inspect_object(where["ip"], TYPE_CODES[point["obj_type"]], point["instance"], **self._link(where))
        if obj["present_value"] is None:
            raise ValueError(f"no value from {format_address(point)} on {point['controller']}")
        slots = obj["priority_array"]
        mine = self._our_override(point, where)
        obj["ours"] = mine is not None
        obj["left"] = seconds_left(mine["until_iso"]) if mine and mine["this_session"] and mine["until_iso"] else None
        obj["priority_8"] = slots[PRIORITY - 1] if slots else None
        return obj

    def _read(self, body: dict) -> dict:
        point, where = self._target(body)
        obj = self.inspect_point(point, where)
        return {"object": obj, "check": check_reading(point, obj["present_value"], body.get("measured"))}

    @staticmethod
    def _slot(point: dict, where: dict) -> dict:
        return {
            "transport": "ip", "target": where["ip"], "port": where["port"], "dnet": where["dnet"],
            "dadr": _ledger_dadr(where["dadr"]), "obj_type": TYPE_CODES[point["obj_type"]],
            "instance": point["instance"], "prop_id": PROP_PRESENT_VALUE, "priority": PRIORITY,
        }

    def _our_override(self, point: dict, where: dict) -> dict | None:
        key = slot_key(**self._slot(point, where))
        fields = ("transport", "target", "port", "dnet", "dadr", "link", "obj_type", "instance", "prop_id", "priority")
        # The last one is the command in effect
        return next((e for e in reversed(self.mgr.ledger.active()) if slot_key(**{f: e[f] for f in fields}) == key), None)

    def has_override(self, point: dict, where: dict) -> bool:
        return self._our_override(point, where) is not None

    def _verify_identity(self, point: dict, where: dict, timeout: float = 3.0) -> None:
        """Addresses move between devices, so check who answers before writing to it."""
        inst = where["device_instance"]
        res = read_property(where["ip"], OBJ_DEVICE, inst, PROP_OBJECT_IDENTIFIER, timeout=timeout, **self._link(where))
        if not res.get("ok") or res.get("value") != (OBJ_DEVICE, inst):
            raise ValueError(f"{where['ip']} is no longer device {inst}. Find {point['controller']} on the network again")

    def _command(self, body: dict) -> dict:
        if self.mgr.read_only:  # say so before looking anything up
            raise PermissionError("server is in Read-Only Safe Mode")
        point, where = self._target(body)
        return self.command_point(point, where, body["value"], confirm=bool(body.get("confirm")), minutes=hold_minutes(body.get("minutes")))

    def command_point(self, point: dict, where: dict, value: object, *, confirm: bool = False, minutes: float | None = None) -> dict:
        """Every Point Checkout command goes through here, so tests get the same guards as the buttons.

        With `minutes`, it is released by itself when the time is up."""
        if self.mgr.read_only:
            raise PermissionError("server is in Read-Only Safe Mode")
        if point["obj_type"] not in COMMAND_TYPES:
            raise ValueError(f"{point['obj_type']} points cannot be commanded")
        value = float(value)
        if point["obj_type"] in ("AO", "AV"):
            lo, hi = point.get("min"), point.get("max")
            if not abs(value) < 1e30:
                raise ValueError("enter a number")
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                raise ValueError(f"{value:g} is outside the range in the points list")
            vtype = "real"
        else:
            if not value.is_integer() or value < 0 or (point["obj_type"] in ("BO", "BV") and value > 1):
                raise ValueError("choose one of the point's states")
            value, vtype = int(value), "enum" if point["obj_type"] in ("BO", "BV") else "unsigned"
        if self.restarts.restarting(where):  # it could accept the command and then lose it
            raise ValueError(f"{point['controller']} is restarting. Wait for it to come back")
        self._verify_identity(point, where)
        before = self.inspect_point(point, where)
        if before["priority_array"] is None:
            raise ValueError(
                f"{point['name']} has no priority array, so a command could not be released. "
                "Change it from Discover & Points if you need to")
        if before["priority_8"] is not None and not before["ours"] and not confirm:
            raise NeedsConfirm(
                f"Someone else has already overridden {point['name']} to {before['priority_8']} at priority 8. "
                "Commanding it replaces that, and releasing it will not bring it back.")
        slot = self._slot(point, where)
        res = self.mgr.tracked_write(
            lambda: write_property(
                where["ip"], slot["obj_type"], slot["instance"], value,
                value_type=vtype, priority=PRIORITY, **self._link(where),
            ),
            value=value, value_type=vtype, old_value=before["present_value"], minutes=minutes, device=where["device_instance"], **slot,
        )
        if not res.get("ok"):
            raise ValueError(f"{point['controller']} refused the command: {res.get('error')}")
        after = self.inspect_point(point, where)
        warning = ""
        if after["active_priority"] is not None and after["active_priority"] < PRIORITY:
            warning = f"The command is not in control: priority {after['active_priority']} is overriding it."
        return {"object": after, "commanded": value, "warning": warning}

    def _release(self, body: dict) -> dict:
        if self.mgr.read_only_locked:
            raise PermissionError("server is locked in Read-Only Safe Mode")
        point, where = self._target(body)
        return self.release_point(point, where, confirm=bool(body.get("confirm")))

    def release_point(self, point: dict, where: dict, *, confirm: bool = False) -> dict:
        self._verify_identity(point, where)
        if self._our_override(point, where) is None and not confirm:
            raise NeedsConfirm(f"BACnetTools did not make the priority 8 override on {point['name']}. Release it anyway?")
        slot = self._slot(point, where)
        res = write_property(
            where["ip"], slot["obj_type"], slot["instance"], 0, value_type="null", priority=PRIORITY, **self._link(where),
        )
        if not res.get("ok"):
            raise ValueError(f"{point['controller']} refused the release: {res.get('error')}")
        obj = self.inspect_point(point, where)
        if obj["priority_array"] is None or obj["priority_8"] is not None:
            raise ValueError(f"{point['name']} still shows a priority 8 override after the release")
        self.mgr.ledger.release_slot(**slot)
        return {"object": {**obj, "ours": False}}

    def _result(self, body: dict) -> dict:
        job, outcome = Job(body["job"]), str(body.get("outcome"))
        if outcome not in OUTCOMES:
            raise ValueError("choose pass, fail or not applicable")
        initials = " ".join(str(body.get("initials") or "").split())
        if not initials:
            raise ValueError("enter your initials")
        point = job.point(body["point"])
        if outcome == "pass" and format_address(point):
            ctrl = next((c for c in self.state(job)["controllers"] if c["name"] == point["controller"]), None)
            if ctrl and ctrl["binding"] and self._our_override(point, ctrl["binding"]):
                raise ValueError(f"release {point['name']} before passing it")
        saved = job.add_result(point["id"], {
            "outcome": outcome, "value": body.get("value"), "measured": body.get("measured"),
            "commanded": body.get("commanded"), "note": str(body.get("note") or "").strip(), "initials": initials,
        }, address=str(body.get("address") or ""))
        return {"result": saved}

    # Functional tests

    @staticmethod
    def _test_save(body: dict) -> dict:
        test_id = body.get("id")
        return {"id": Job(body["job"]).save_test(clean_test(body["test"]), int(test_id) if test_id is not None else None)}

    @staticmethod
    def _test_remove(body: dict) -> dict:
        Job(body["job"]).remove_test(int(body["id"]))
        return {}

    @staticmethod
    def _test_copy(body: dict) -> dict:
        """Copy tests from another job. One whose name is already used here is left alone."""
        job, source = Job(body["job"]), Job(body["source"])
        have = {t["name"].casefold() for t in job.load()["tests"] if t.get("active", True)}
        copied, skipped = [], []
        for t in source.load()["tests"]:
            if not t.get("active", True):
                continue
            if t["name"].casefold() in have:
                skipped.append(t["name"])
            else:
                job.save_test(clean_test(t))
                copied.append(t["name"])
        return {"copied": copied, "skipped": skipped}

    def _test_start(self, body: dict) -> dict:
        initials = " ".join(str(body.get("initials") or "").split())
        if not initials:
            raise ValueError("enter your initials")
        if self.snapshots.running():
            raise ValueError("wait for the snapshot to finish, or it would record what this test commands")
        self._nothing_held()
        job = Job(body["job"])
        state = self.state(job)
        test = next((t for t in state["tests"] if t["id"] == int(body["test"])), None)
        if test is None:
            raise JobError("that test is no longer in the job")
        if body["text"] != test["text"]:  # the tech agreed to the steps they were shown
            raise JobError("this test was changed in another window, so look at it again")
        if self.mgr.read_only and any(s["action"] == "set" for s in test["steps"]):
            raise PermissionError("server is in Read-Only Safe Mode, and this test commands points")
        problems = {c["name"]: c["problems"] for c in test["controllers"]}
        bindings = {c["name"]: c["binding"] for c in state["controllers"]}
        targets = []
        for name in dict.fromkeys(str(c) for c in body["controllers"]):
            if name not in problems:
                raise JobError(f"{name} is not in the points list")
            if problems[name]:
                raise ValueError(f"{name}: {problems[name][0]}")
            if bindings[name] is None:
                raise ValueError(f"{name} has not been found on the network yet")
            targets.append({
                "controller": name, "where": bindings[name], "points": [p for p in state["points"] if p["controller"] == name],
            })
        if not targets:
            raise ValueError("choose at least one controller")
        self.runner.start(job, test, targets, initials)
        return self.runner.status()

    def _by_hand(self, body: dict) -> dict:
        """A result the tech gives without running the test. The reason is kept, so nobody takes it for an automatic one."""
        outcome, note = str(body.get("outcome")), str(body.get("note") or "").strip()[:1000]
        if outcome not in OUTCOMES:
            raise ValueError("choose pass, fail or not applicable")
        initials = self._initials(body)
        if not note:
            raise ValueError("say how you checked it, or why it does not apply")
        return {"outcome": outcome, "initials": initials, "manual": True, "detail": f"Marked by hand: {note}",
                "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}

    def _test_mark(self, body: dict) -> dict:
        """Mark a functional test on one controller by hand. This works even if the test cannot be run there."""
        result = self._by_hand(body)
        if self.runner.running():
            raise ValueError("wait for the test to finish first")
        job, name = Job(body["job"]), str(body["controller"])
        state = self.state(job)
        test = next((t for t in state["tests"] if t["id"] == int(body["test"])), None)
        if test is None:
            raise JobError("that test is no longer in the job")
        if body["text"] != test["text"]:
            raise JobError("this test was changed in another window, so look at it again")
        own = [p for p in state["points"] if p["controller"] == name]
        if not own:
            raise JobError(f"{name} is not in the points list")
        return {"id": job.add_run({
            **result, "test_id": test["id"], "name": test["name"], "controller": name, "unreleased": [],
            "steps": [{"text": "Checked by the tech", "outcome": result["outcome"], "detail": result["detail"]}],
            "basis": basis(test, resolve(test, name, own)[0])})}

    def _test_stop(self, _body: dict) -> dict:
        self.runner.stop()
        return self.runner.status()

    def _test_answer(self, body: dict) -> dict:
        self.runner.answer(int(body["ask"]), bool(body["ok"]), " ".join(str(body.get("note") or "").split())[:500])
        return {}

    # Balancing

    @staticmethod
    def _balance_setup(body: dict) -> dict:
        Job(body["job"]).save_balance_setup(clean_setup(dict(body["setup"])))
        return {}

    def _balance_designs(self, body: dict) -> dict:
        """Set design airflows from pasted lines, or for one `controller`."""
        job = Job(body["job"])
        names = [c["name"] for c in self.state(job)["controllers"]]
        if body.get("controller") is None:
            designs = parse_designs(str(body.get("text") or ""), names)
        elif body["controller"] in names:
            designs = {body["controller"]: clean_design(dict(body["design"]))}
        else:
            raise JobError(f"{body['controller']} is not in the points list")
        job.save_designs(designs)
        return {"count": len(designs)}

    def _balance_read(self, body: dict) -> dict:
        """What one box shows now for its airflow, setpoint and flow factor."""
        job, name = Job(body["job"]), str(body["controller"])
        points = [p for p in job.load()["points"] if p.get("active", True)]
        tagged = next((b["points"] for b in self._box_rows(job.info(), points) if b["name"] == name), {})
        problems = [] if "flow" in tagged else ["no point is matched to this box's airflow"]
        where = self._where(job, name)
        out = {}
        for role, point in ((r, tagged[r]) for r in ROLES if r in tagged):
            obj = self.inspect_point(point, where)
            value = clean_value(obj["present_value"])
            value = value if role == "factor" else show_flow(value)
            if role == "flow" and (obj.get("status_flags") or {}).get("fault"):
                problems.append(f"{point['name']} is in fault")
            out[role] = {"point": point["id"], "address": format_address(point), "name": point["name"], "value": value,
                         "units": point.get("units") or "", "ours": obj["ours"], "command": point["obj_type"] in COMMAND_TYPES, "overridden": obj["priority_8"] is not None, "left": obj["left"]}
        return {"points": out, "problems": problems}

    def _balance_record(self, body: dict) -> dict:
        return {"result": Job(body["job"]).add_flow(str(body["controller"]), body, self._initials(body))}

    # Group commands

    def _nothing_held(self) -> None:
        """Tests and snapshots must not start while something else is commanding points."""
        if self.group.running():
            raise ValueError("release the group commands first")
        if self.vav.running():
            raise ValueError("wait for the VAV tests to finish first")

    def _group_start(self, body: dict) -> dict:
        """Hold the same point at one value on many controllers, until the time is up. Other points can be held too."""
        if self.mgr.read_only:
            raise PermissionError("server is in Read-Only Safe Mode")
        if self.runner.running() or self.snapshots.running() or self.vav.running():
            raise ValueError("wait for the test or snapshot to finish first")
        job, hold = Job(body["job"]), clean_hold(body)
        state = self.state(job)
        bindings = {c["name"]: c["binding"] for c in state["controllers"]}
        role, hold["point"] = self._group_role(job.info(), hold["point"])
        tagged = {b["name"]: b["points"] for b in self._box_rows(job.info(), state["points"])} if role else {}
        targets = []
        for name in dict.fromkeys(str(c) for c in body["controllers"]):
            own = [p for p in state["points"] if p["controller"] == name]
            if role:
                point = tagged.get(name, {}).get(role)
                found, problems = {hold["point"]: point}, [] if point else [f"no point is matched to {hold['point']}"]
            else:
                found, problems = resolve({"steps": [{"action": "set", "point": hold["point"]}]}, name, own)
            if problems:
                raise ValueError(f"{name}: {problems[0]}")
            if bindings.get(name) is None:
                raise ValueError(f"{name} has not been found on the network yet")
            targets.append({"point": found[hold["point"]], "where": bindings[name]})
        if not targets:
            raise ValueError("choose at least one controller")
        self.group.command(job.path.stem, hold, targets)
        return self.group.status()

    @staticmethod
    def _group_role(meta: dict, ref: str) -> tuple[str, str]:
        """A group command names one point name, or `role:` and a generic point so that each box uses its own point."""
        generic = generic_points(meta.get("generic", {}))
        kind, _, role = ref.partition(":")
        return (role, generic[role][0]) if kind == "role" and role in box_commands(generic) else ("", ref)

    def _group_stop(self, _body: dict) -> dict:
        self.group.stop(wait=0.5)
        return self.group.status()

    def _group_release(self, body: dict) -> dict:
        job = Job(body["job"])
        self.group.release(job.path.stem, self._group_role(job.info(), str(body.get("point") or ""))[1], {str(c) for c in body["controllers"]})
        return self.group.status()

    @staticmethod
    def _tags_save(body: dict) -> dict:
        job = Job(body["job"])
        job.save_tags(clean_tags(dict(body["tags"]), generic_points(job.info().get("generic", {}))))
        return {}

    def _generic_save(self, body: dict) -> dict:
        if self.group.status()["items"]:
            raise ValueError("release the points held in group control first")
        own = clean_generic([dict(r) for r in body["points"]])
        Job(body["job"]).save_generic(own, set(generic_points(own)))
        return {}

    @staticmethod
    def _match_rows(job: Job) -> tuple[list[dict], dict]:
        meta = job.info()
        return JobApi._names(meta, [p for p in job.load()["points"] if p.get("active", True)]), generic_points(meta.get("generic", {}))

    def _tags_ask(self, body: dict) -> dict:
        """The text to give to an LLM. It is shown to the tech and sent nowhere."""
        return {"text": llm_prompt(*self._match_rows(Job(body["job"])))}

    def _tags_reply(self, body: dict) -> dict:
        """Check an LLM's reply. Nothing is saved until the tech approves it."""
        found, left_out = read_llm_reply(str(body.get("text") or "")[:1_000_000], *self._match_rows(Job(body["job"])))
        return {"matches": found, "left_out": left_out}

    def _group_read(self, body: dict) -> dict:
        """Live values for some boxes. Boxes behind the same router are read in turn, so its trunk is not flooded."""
        state = Job(body["job"]).load()
        meta, points = state["meta"], [p for p in state["points"] if p.get("active", True)]
        wanted = {str(c) for c in body["controllers"]}
        ids = controller_instances(points)
        out: dict[str, dict] = {}
        by_address: dict[tuple, list[tuple]] = {}
        for b in self._box_rows(meta, points):
            if b["name"] in wanted:
                where = self._current_binding(meta, b["name"], ids[b["name"]])
                if where is None:
                    out[b["name"]] = {"error": "not found yet"}
                else:
                    by_address.setdefault((where["ip"], where["port"]), []).append((b, where))
        if by_address:
            with ThreadPoolExecutor(min(8, len(by_address))) as pool:
                for part in pool.map(lambda boxes: [(b["name"], self.read_box(b["points"], where)) for b, where in boxes], by_address.values()):
                    out.update(part)
        return {"boxes": out}

    def read_box(self, points: dict[str, dict], where: dict) -> dict:
        """The present value of each point on one box, in one request where the controller allows it."""
        objects = {(TYPE_CODES[p["obj_type"]], p["instance"]): None for p in points.values()}
        link = self._link(where)
        try:
            res = read_property_multiple(where["ip"], [(*o, [PROP_PRESENT_VALUE, PROP_STATUS_FLAGS]) for o in objects], timeout=2.0, **link)
            if res.get("ok"):
                for o in res.get("objects") or []:
                    objects[(o["obj_type"], o["instance"])] = {p["property"]: p["value"] for p in o["properties"] if "value" in p}
            else:  # no ReadPropertyMultiple, or the reply was too big
                for o in objects:
                    one = read_property(where["ip"], *o, PROP_PRESENT_VALUE, timeout=2.0, **link)
                    objects[o] = {PROP_PRESENT_VALUE: one.get("value")} if one.get("ok") else None
        except (TimeoutError, OSError):
            return {"error": "did not answer"}
        values = {}
        for role, p in points.items():
            got = objects[(TYPE_CODES[p["obj_type"]], p["instance"])] or {}
            flags = got.get(PROP_STATUS_FLAGS)
            values[role] = {"value": show_flow(clean_value(got.get(PROP_PRESENT_VALUE))), "fault": bool(isinstance(flags, list) and len(flags) > 1 and flags[1])}
        return {"values": values}

    # VAV tests

    @staticmethod
    def _vav_settings(meta: dict, points: list[dict]) -> dict:
        return clean_vav_settings(meta.get("vav_settings") or {}, celsius=uses_celsius(JobApi._box_rows(meta, points)))

    def _vav_start(self, body: dict) -> dict:
        if self.mgr.read_only:
            raise PermissionError("server is in Read-Only Safe Mode")
        initials, job = self._initials(body), Job(body["job"])
        if self.runner.running() or self.snapshots.running():
            raise ValueError("wait for the test or snapshot to finish first")
        self._nothing_held()
        state = job.load()
        meta, points = state["meta"], [p for p in state["points"] if p.get("active", True)]
        boxes = {b["name"]: b["points"] for b in self._box_rows(meta, points)}
        settings = clean_vav_settings(dict(body["settings"]), celsius=uses_celsius([{"points": b} for b in boxes.values()]))
        chosen = [part for part in VAV_PARTS if settings[part]]
        if not chosen:
            raise ValueError("choose the damper test, the reheat valve test, or both")
        ids, targets = controller_instances(points), []
        for name in dict.fromkeys(str(c) for c in body["controllers"]):
            if name not in boxes:
                raise JobError(f"{name} has no damper or valve points")
            problems = {part: vav_problem(part, boxes[name]) for part in chosen}
            if all(problems.values()):
                raise ValueError(f"{name}: {next(iter(problems.values()))}")
            where = self._current_binding(meta, name, ids[name])
            if where is None:
                raise ValueError(f"{name} has not been found on the network yet")
            targets.append({"controller": name, "where": where, "points": boxes[name], "parts": [p for p in chosen if not problems[p]],
                            "design": (meta.get("designs", {}).get(name) or {}).get("max")})
        if not targets:
            raise ValueError("choose at least one box")
        job.save_vav_settings(settings)
        self.vav.start(job, settings, targets, initials)
        return self.vav.status()

    def _vav_mark(self, body: dict) -> dict:
        """Mark a damper or reheat valve test on one box by hand. This works even if the box cannot be tested automatically."""
        result, name, part = self._by_hand(body), str(body["controller"]), str(body.get("part"))
        if self.vav.running():
            raise ValueError("wait for the VAV tests to finish first")
        if part not in VAV_PARTS:
            raise ValueError("choose the damper or the reheat valve test")
        job = Job(body["job"])
        state = job.load()
        points = [p for p in state["points"] if p.get("active", True)]
        box = next((b for b in self._box_rows(state["meta"], points) if b["name"] == name), None)
        if box is None:
            raise JobError(f"{name} has no damper or valve points")
        job.add_vav_results([{**result, "controller": name, "part": part, "readings": {}, "seen": "", "basis": vav_basis(part, box["points"])}])
        return {}

    def _vav_stop(self, _body: dict) -> dict:
        self.vav.stop(wait=0.5)
        return self.vav.status()

    # Issues

    @staticmethod
    def _issue_save(body: dict) -> dict:
        issue_id = body.get("id")
        return {"id": Job(body["job"]).save_issue(
            dict(body["issue"]), str(body.get("initials") or ""), int(issue_id) if issue_id is not None else None)}

    # Snapshots and trends

    def snapshot(self, controller: str, where: dict) -> dict:
        """Every point on one controller, with values as plain JSON."""
        self._verify_identity({"controller": controller}, where)
        link = self._link(where)
        snap = snapshot_controller(where["ip"], device_instance=where["device_instance"], **link)

        def plain(v):
            return v if v is None or isinstance(v, (bool, str)) else clean_value(v) if isinstance(v, (int, float)) else str(v)

        return {
            "points": [{k: plain(v) for k, v in p.items()} for p in snap["points"]],
            "complete": snap["complete"], "warnings": [str(w) for w in snap["warnings"]],
        }

    def read_value(self, point: dict, where: dict) -> float | int | None:
        res = read_property(
            where["ip"], TYPE_CODES[point["obj_type"]], point["instance"], PROP_PRESENT_VALUE, timeout=2.0, **self._link(where))
        return clean_value(res.get("value")) if res.get("ok") else None

    @staticmethod
    def _initials(body: dict) -> str:
        initials = " ".join(str(body.get("initials") or "").split())[:8]
        if not initials:
            raise ValueError("enter your initials")
        return initials

    def _snapshot_start(self, body: dict) -> dict:
        initials, job = self._initials(body), Job(body["job"])
        label = " ".join(str(body.get("label") or "").split())[:80]
        if not label:
            raise ValueError("name the snapshot, such as Before changes")
        if self.runner.running():
            raise ValueError("wait for the functional test to finish, or the snapshot would record what it commands")
        self._nothing_held()
        wanted = {str(c) for c in body["controllers"]}
        targets = [{"controller": c["name"], "where": c["binding"]} for c in self.state(job)["controllers"] if c["name"] in wanted]
        missing = next((t["controller"] for t in targets if t["where"] is None), None)
        if missing:
            raise ValueError(f"{missing} has not been found on the network yet")
        if not targets:
            raise ValueError("choose at least one controller")
        return {"id": self.snapshots.start(job, targets, label, initials)}

    def _snapshot_stop(self, _body: dict) -> dict:
        self.snapshots.stop(wait=0.5)
        return {}

    @staticmethod
    def _compare_snapshots(job: Job, before: int, after: int) -> dict:
        heads = {s["id"]: s for s in job.load()["snapshots"]}
        if before == after:
            raise ValueError("choose two different snapshots")
        return {
            "controllers": compare_job_snapshots(job.snapshot_data(before), job.snapshot_data(after)),
            "before": heads[before], "after": heads[after],
        }

    def _trend_start(self, body: dict) -> dict:
        initials, job, trend = self._initials(body), Job(body["job"]), clean_trend(body)
        targets = []
        for point_id in trend["points"]:
            point = job.point(point_id)
            if not format_address(point):
                raise ValueError(f"{point['name']} has no BACnet address in the list")
            targets.append({"point": point, "where": self._where(job, point["controller"])})
        for t in {t["point"]["controller"]: t for t in targets}.values():
            self._verify_identity(t["point"], t["where"])
        return {"id": self.trends.start(job, {**trend, "initials": initials}, targets)}

    def _trend_stop(self, _body: dict) -> dict:
        self.trends.stop(wait=0.5)
        return {}

    def _recording_remove(self, body: dict) -> dict:
        kind, row_id = str(body["kind"]), int(body["id"])
        if kind not in ("snapshot", "trend"):
            raise ValueError("choose a snapshot or a trend")
        job, worker = Job(body["job"]), self.snapshots if kind == "snapshot" else self.trends
        now = worker.status()
        if now["running"] and now["job"] == job.path.stem and now["id"] == row_id:
            raise ValueError(f"stop this {kind} before removing it")
        job.remove_recording(kind, row_id)
        return {}

    # Team

    @contextlib.contextmanager
    def _quiet(self):
        """Syncing can change the points and tests a running test is using, so it waits its turn."""
        if self.runner.running() or self.vav.running() or self.group.running():
            raise ValueError("wait for the test or group command to finish, then sync")
        if not self._syncing.acquire(blocking=False):
            raise ValueError("a sync is already running")
        try:
            yield
        finally:
            self._syncing.release()

    @staticmethod
    def _team_folders(_body: dict) -> dict:
        return {"folders": suggest_folders()}

    @staticmethod
    def _team_find(body: dict) -> dict:
        return {"jobs": find_shared(str(body["folder"]))}

    def _team_share(self, body: dict) -> dict:
        with self._quiet():
            return share_job(Job(body["job"]), str(body["folder"]), str(body.get("initials") or ""))

    def _team_join(self, body: dict) -> dict:
        with self._quiet():
            return {"job": join_job(str(body["folder"]), str(body.get("initials") or ""))}

    def _team_sync(self, body: dict) -> dict:
        """`initials` and `folder` are only given to change them."""
        with self._quiet():
            return sync_job(Job(body["job"]), who=body.get("initials"), folder=body.get("folder"))

    def _team_list(self, body: dict) -> dict:
        """Take over the points list. Syncing first means the takeover starts from the latest list."""
        job = Job(body["job"])
        with self._quiet():
            sync_job(job)
            team = team_status(job)
            if team["leading"]:
                return {}
            if not body.get("confirm"):
                raise NeedsConfirm(f"{team['lead'] or 'Another tech'} keeps the points list now. Changes they have not synced yet "
                                   "will need sorting out by hand. Take it over?")
            take_list(job)
            return sync_job(job)

    def _team_choose(self, body: dict) -> dict:
        job = Job(body["job"])
        with self._quiet():
            choose(job, str(body["key"]), str(body["version"]))
            return sync_job(job)

    # Report

    def _summary(self, state: dict, points: list[dict], tests: list[dict]) -> dict:
        overridden = 0
        if self.mgr.ledger.active():
            bindings = {n: self._current_binding(state["meta"], n, ids) for n, ids in controller_instances(points).items()}
            overridden = sum(
                bool(p["address"] and bindings[p["controller"]] and self._our_override(p, bindings[p["controller"]])) for p in points)
        return summary(points, tests, state["issues"], overridden, self._startup(state, points)[1], self._flows(state, points),
                       counted_vav(self._vav_rows(state, points)))

    @staticmethod
    def _report_save(body: dict) -> dict:
        Job(body["job"]).save_report(clean_details(dict(body["report"])))
        return {}

    def _signoff(self, body: dict) -> dict:
        job, given = Job(body["job"]), clean_signoff(body)
        state = job.load()
        points = self._with_status(state)
        tests = self._tests(state, points)
        now = self._summary(state, points, tests)
        if now["outstanding"] and not body.get("confirm"):
            raise NeedsConfirm(f"Still outstanding: {', '.join(now['outstanding'])}. Record the sign-off anyway?")
        return {"id": job.add_signoff({
            **given, "summary": signoff_text(now),
            "fingerprint": fingerprint(points, tests, state["issues"], self._startup(state, points)[1], self._flows(state, points),
                                       counted_vav(self._vav_rows(state, points)))})}

    @staticmethod
    def _signoff_withdraw(body: dict) -> dict:
        Job(body["job"]).withdraw_signoff(int(body["id"]))
        return {}

    def _report(self, job: Job, state: dict) -> str:
        points = self._with_status(state)
        tests = self._tests(state, points)
        details = clean_details(state["meta"].get("report") or {})
        have = {s["id"] for s in state["snapshots"]}
        pair = (details["before"], details["after"])
        compare = self._compare_snapshots(job, *pair) if set(pair) <= have and pair[0] != pair[1] else None
        listed = {t["id"] for t in state["trends"]}
        units, startup = self._startup(state, points)
        flows, vav = self._flows(state, points), counted_vav(self._vav_rows(state, points))
        return render_job_report({
            "name": state["meta"]["name"], "revision": state["meta"]["revision"], "details": details,
            "generated": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "points": points, "tests": tests, "runs": {r["id"]: r for r in state["runs"]}, "issues": state["issues"],
            "summary": self._summary(state, points, tests), "fingerprint": fingerprint(points, tests, state["issues"], startup, flows, vav),
            "flows": flows, "vav": vav, "units": units, "startup": startup, "compare": compare, "trends": [job.trend(t) for t in details["trends"] if t in listed], "signoffs": state["signoffs"],
        })
