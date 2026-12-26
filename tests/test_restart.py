"""Restarting a controller: what its answers mean, the password, and watching it come back."""

import json
import time
import unittest
from pathlib import Path
from unittest import mock

from bacnet_tools import bacnet, job_store, restart
from bacnet_tools import device as dv
from bacnet_tools.bip.client import reinitialize_device
from tests.test_job_checkout import HEAD, JobCase
from tests.test_safety_fixes import DeviceCase, reply

LIST = HEAD + "V1,77,Out,AO-1,%,0-100,2\n"


class RuleTests(unittest.TestCase):
    def test_answers(self):
        error = {"ok": False, "pdu": "Error", "error": "class=4 code=26"}
        self.assertEqual(restart.read_reply({"ok": True}, False)[0], "accepted")
        self.assertIn("asks for", restart.read_reply(error, False)[1])
        self.assertIn("did not accept", restart.read_reply(error, True)[1])
        missing = {"ok": False, "pdu": "Reject", "error": "reason=5"}
        self.assertEqual([restart.read_reply(missing, sent)[0] for sent in (False, True)], ["password", "refused"])
        self.assertIn("does not support", restart.read_reply({"ok": False, "pdu": "Reject", "error": "reason=9"}, False)[1])
        self.assertEqual(restart.read_reply({"ok": False, "pdu": "Abort", "error": "reason=5"}, False)[0], "refused")

    def test_what_counts_as_back(self):
        def judge(seconds, online, quiet, new):
            return restart.judge(seconds, online=online, went_quiet=quiet, new_start=new)

        self.assertEqual(judge(2, True, False, True), "back")  # too quick to notice, but it reports a new start time
        self.assertEqual(judge(9, True, True, None), "back")
        self.assertIsNone(judge(9, True, True, False))  # a missed answer, but the start time is the old one
        self.assertEqual(judge(60, True, True, False), "unsure")
        self.assertIsNone(judge(9, True, False, None))
        self.assertEqual(judge(60, True, False, None), "unsure")
        self.assertIsNone(judge(179, False, True, None))
        self.assertEqual(judge(180, False, True, None), "silent")

    def test_password_length(self):
        self.assertEqual([restart.clean_password(p) for p in (None, "", " a ")], [None, None, " a "])
        with self.assertRaises(ValueError) as caught:
            restart.clean_password("s3cret" * 4)
        self.assertNotIn("s3cret", str(caught.exception))


class Controller:
    """A controller that can want a password, go quiet after a restart, and report when it started."""

    def __init__(self, password=None, quiet=0.3, start_time=False, answers=True, restarts=True):
        self.password, self.quiet, self.start_time, self.answers, self.restarts = password, quiet, start_time, answers, restarts
        self.requests, self.started, self.silent_until = [], 1, 0.0

    def __call__(self, apdu, addr, sock):
        if time.monotonic() < self.silent_until:
            return True
        if apdu.pdu_type != bacnet.PDU_CONFIRMED:
            return False
        if apdu.service == dv.SVC_READ_PROPERTY and apdu.body[-1] == 203 and self.start_time:
            reply(sock, addr, bytes([0x30, apdu.invoke_id, 12]) + apdu.body + b"\x3e\x19" + bytes([self.started]) + b"\x3f")
            return True
        if apdu.service != dv.SVC_REINITIALIZE_DEVICE:
            return False
        sent = apdu.body[2:]
        self.requests.append(apdu.body)
        if self.password and self.password.encode() not in sent:
            reply(sock, addr, bytes([0x50, apdu.invoke_id, 20, 0x91, 4, 0x91, 26]))
            return True
        if self.answers:
            reply(sock, addr, bytes([0x20, apdu.invoke_id, 20]))
        if self.restarts:
            self.started += 1
            self.silent_until = time.monotonic() + self.quiet
        return True


class RestartTests(JobCase):
    def setUp(self):
        super().setUp()
        for name, value in (("CHECK_EVERY", 0.05), ("CHECK_TIMEOUT", 0.1)):
            p = mock.patch(f"bacnet_tools.restart_runner.{name}", value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.api.restarts.stop, 5)

    def begin(self, **kw):
        self.controller = Controller(**kw)
        self.dev = self.fake(hook=self.controller)
        self.slug = self.job(LIST)
        self.post("/api/job/controllers/bind", job=self.slug, controller="V1", ip="127.0.0.1", port=self.dev.port)

    def restart(self, **kw):
        return self.post("/api/job/controllers/restart", job=self.slug, controller="V1", **{"confirm": True, **kw})

    def outcome(self):
        self.api.restarts._thread.join(10)
        return self.api.get("/api/job/restart/status", {})[0]

    def test_it_asks_first_then_restarts_and_waits_for_it_to_come_back(self):
        self.begin()
        asked = self.restart(confirm=False)
        self.assertIn("stops controlling", asked["confirm"])
        self.assertEqual(self.controller.requests, [])
        self.assertTrue(self.restart()["ok"])
        done = self.outcome()
        self.assertEqual((done["outcome"], done["running"], done["controller"]), ("back", False, "V1"))
        self.assertEqual(self.controller.requests, [b"\x09\x01"])  # one warm start, no password

    def test_a_restart_too_quick_to_notice_shows_in_the_start_time(self):
        self.begin(quiet=0, start_time=True)
        self.restart()
        self.assertEqual(self.outcome()["outcome"], "back")

    def nothing_happens(self, start_time):
        self.begin(restarts=False, start_time=start_time)
        with mock.patch("bacnet_tools.restart.UNSURE_AFTER", 0.5):
            self.restart()
            self.assertEqual(self.outcome()["outcome"], "unsure")

    def test_an_accepted_request_that_does_nothing_is_not_called_a_restart(self):
        self.nothing_happens(start_time=False)

    def test_an_unchanged_start_time_is_not_called_a_restart(self):
        self.nothing_happens(start_time=True)

    def test_a_controller_that_stays_down_is_reported(self):
        self.begin(quiet=60)
        with mock.patch("bacnet_tools.restart.SILENT_AFTER", 0.5):
            self.restart()
            self.assertEqual(self.outcome()["outcome"], "silent")

    def test_an_unanswered_request_is_never_sent_twice(self):
        self.begin(answers=False, quiet=1)
        with mock.patch("bacnet_tools.restart_runner.reinitialize_device",
                        lambda *a, **kw: reinitialize_device(*a, **{**kw, "timeout": 0.2})):
            self.restart()
        self.assertEqual(self.outcome()["outcome"], "back")
        self.assertEqual(len(self.controller.requests), 1)

    def test_the_password_is_asked_for_checked_and_remembered_only_in_memory(self):
        self.begin(password="s3cret-pw")
        self.assertIn("asks for a password", self.restart()["password"])
        self.assertIn("did not accept", self.restart(password="wrong-pw")["password"])
        self.assertEqual(len(self.controller.requests), 2)  # nothing is retried by itself
        self.assertNotIn("password", self.restart(password="s3cret-pw"))
        status = self.outcome()
        self.assertEqual(status["outcome"], "back")
        self.assertNotIn("password", self.restart())  # not asked again
        self.outcome()
        kept = json.dumps([status, self.state(self.slug)], default=str)
        files = b"".join(p.read_bytes() for p in Path(job_store.jobs_dir()).parent.rglob("*") if p.is_file())
        for secret in ("s3cret-pw", "wrong-pw"):
            self.assertNotIn(secret, kept)
            self.assertNotIn(secret.encode(), files)

    def test_a_password_that_was_changed_is_asked_for_again(self):
        self.begin(password="old-one")
        self.restart(password="old-one")
        self.outcome()
        self.controller.password = "new-one"
        self.assertIn("did not accept", self.restart()["password"])
        self.assertIn("asks for", self.restart()["password"])  # the old one was forgotten

    def test_a_remembered_password_is_not_tried_on_another_controller(self):
        self.begin(password="only-v1")
        self.restart(password="only-v1")
        self.outcome()
        other = Controller()
        second = self.fake(dv.VirtualDevice(instance=78), hook=other)
        self.load(self.slug, LIST + "V2,78,Out,AO-1,%,0-100,2\n")
        self.post("/api/job/controllers/bind", job=self.slug, controller="V2", ip="127.0.0.1", port=second.port)
        self.post("/api/job/controllers/restart", job=self.slug, controller="V2", confirm=True)
        self.outcome()
        self.assertEqual(other.requests, [b"\x09\x01"])

    def test_it_is_refused_when_it_should_be(self):
        self.begin()
        self.mgr.read_only = True
        with self.assertRaises(PermissionError):
            self.restart(confirm=False)
        self.mgr.read_only = False
        for worker in ("runner", "group", "vav", "snapshots"):
            with mock.patch.object(getattr(self.api, worker), "running", return_value=True), self.assertRaisesRegex(ValueError, "finish"):
                self.restart()
        self.dev.device.instance = 99  # the address now belongs to something else
        with self.assertRaisesRegex(ValueError, "no longer device 77"):
            self.restart()
        self.assertEqual(self.controller.requests, [])

    def test_a_controller_without_the_service_says_so(self):
        self.begin()
        self.dev.hook = None  # the virtual device does not offer it
        with self.assertRaisesRegex(ValueError, "V1: the controller refused"):
            self.restart()
        self.assertFalse(self.api.restarts.restarting(self.state(self.slug)["controllers"][0]["binding"]))

    def test_one_at_a_time_and_no_commands_meanwhile(self):
        self.begin(quiet=1)
        self.restart()
        with self.assertRaisesRegex(ValueError, "still restarting"):
            self.restart()
        self.assertEqual(len(self.controller.requests), 1)
        point = self.state(self.slug)["points"][0]
        body = {"job": self.slug, "point": point["id"], "address": point["address"], "value": 50}
        with self.assertRaisesRegex(ValueError, "is restarting"):
            self.post("/api/job/point/command", **body)
        self.outcome()
        self.post("/api/job/point/command", **body)
        self.assertIn("1 override on it", self.restart(confirm=False)["confirm"])


class ClientTests(DeviceCase):
    def test_the_command_line_does_not_send_it_twice_either(self):
        controller = Controller(answers=False, quiet=0)
        dev = self.fake(hook=controller)
        with self.assertRaises(TimeoutError):
            reinitialize_device("127.0.0.1", 1, target_port=dev.port, timeout=0.2)
        self.assertEqual(len(controller.requests), 1)


if __name__ == "__main__":
    unittest.main()
