"""Point checkout for the Job screen: job files, live reads and tracked commands (I/O adapter).

`JobApi` serves the `/api/job*` paths of `web.py`. Commands use priority 8 and go
through the workbench's override ledger, so Release All covers them too.
"""

from __future__ import annotations

from .bip.bvlc import DEFAULT_BIP_PORT
from .bip.client import discover_with_meta, inspect_object, read_property, walk_device, write_property
from .bip.foreign import parse_bbmd
from .device import OBJ_DEVICE, PROP_OBJECT_IDENTIFIER, PROP_PRESENT_VALUE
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
from .job_store import Job, JobError, create_job, list_jobs
from .ledger import slot_key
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

    def close(self) -> None:
        """Stop a running test and wait while it releases its points."""
        if self.runner.running():
            self.runner.stop(wait=30)

    # --- GET ---

    def get(self, path: str, q: dict) -> tuple[object, str | None]:
        """Return `(payload, download name)`; the name is None for JSON."""
        if path == "/api/jobs":
            return {"jobs": list_jobs()}, None
        if path == "/api/job/template.csv":
            return template_csv(), "points-template.csv"
        if path == "/api/job/test/status":
            return self.runner.status(), None
        job = Job(q.get("job", [""])[0])
        if path == "/api/job":
            return self.state(job), None
        state = job.load()
        if path == "/api/job/test/run":
            run = next((r for r in state["runs"] if str(r["id"]) == q.get("run", [""])[0]), None)
            if run is None:
                raise JobError("run not found")
            return {"run": run}, None
        points = self._with_status(state)
        slug = job.path.stem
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
                    "last": {k: run[k] for k in ("id", "outcome", "initials", "ts", "detail")} if run else None,
                })
            out.append({
                **{k: t[k] for k in ("id", "name", "purpose", "keep_going", "steps")},
                "text": [describe_step(s) for s in t["steps"]], "controllers": rows,
            })
        return out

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
        return {
            "job": job.path.stem, "name": state["meta"]["name"], "path": str(job.path),
            "revision": state["meta"]["revision"], "points": points, "controllers": controllers,
            "progress": progress(points), "command_types": sorted(COMMAND_TYPES),
            "revisions": [{**r, "changes": r["changes"][:200]} for r in state["revisions"][:20]],
            "tests": self._tests(state, points), "test_starters": starter_tests(),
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
    def _import_plan(job: Job, body: dict):
        rows = parse_table(str(body.get("text") or ""))
        remembered = job.info()["columns"]
        cols = guess_columns(rows, remembered)
        if body.get("header_row") is not None:
            cols["header_row"] = int(body["header_row"])
            cols["headers"] = rows[cols["header_row"]] if 0 <= cols["header_row"] < len(rows) else []
        if body.get("mapping") is not None:
            cols["mapping"] = {f: int(c) for f, c in body["mapping"].items() if f in COLUMNS and c not in (None, "")}
        parsed = read_points(rows, cols["header_row"], cols["mapping"], str(body.get("controller") or ""))

        def make_plan(existing, tested):
            return plan_revision(
                existing, parsed["points"], tested,
                remove_unlisted_controllers=bool(body.get("remove_unlisted_controllers")),
                retest_renamed=bool(body.get("retest_renamed")),
            )

        return cols, parsed, make_plan

    def _preview(self, body: dict) -> dict:
        job = Job(body["job"])
        rows = parse_table(str(body.get("text") or ""))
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
        columns = {f: cols["headers"][c] for f, c in cols["mapping"].items() if c < len(cols["headers"]) and cols["headers"][c]}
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
        obj["ours"] = self._our_override(point, where) is not None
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
        return next((e for e in self.mgr.ledger.active() if slot_key(**{f: e[f] for f in fields}) == key), None)

    def has_override(self, point: dict, where: dict) -> bool:
        return self._our_override(point, where) is not None

    def _verify_identity(self, point: dict, where: dict) -> None:
        """Addresses move between devices, so check who answers before writing to it."""
        inst = where["device_instance"]
        res = read_property(where["ip"], OBJ_DEVICE, inst, PROP_OBJECT_IDENTIFIER, **self._link(where))
        if not res.get("ok") or res.get("value") != (OBJ_DEVICE, inst):
            raise ValueError(f"{where['ip']} is no longer device {inst}. Find {point['controller']} on the network again")

    def _command(self, body: dict) -> dict:
        if self.mgr.read_only:  # say so before looking anything up
            raise PermissionError("server is in Read-Only Safe Mode")
        point, where = self._target(body)
        return self.command_point(point, where, body["value"], confirm=bool(body.get("confirm")))

    def command_point(self, point: dict, where: dict, value: object, *, confirm: bool = False) -> dict:
        """Every Point Checkout command goes through here, so tests get the same guards as the buttons."""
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
            value=value, value_type=vtype, old_value=before["present_value"], **slot,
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

    def _test_stop(self, _body: dict) -> dict:
        self.runner.stop()
        return self.runner.status()

    def _test_answer(self, body: dict) -> dict:
        self.runner.answer(int(body["ask"]), bool(body["ok"]), " ".join(str(body.get("note") or "").split())[:500])
        return {}
