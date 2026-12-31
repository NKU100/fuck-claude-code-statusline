"""Local named pipe protocol checks using controlled Git Bash only."""

import json
import os
import subprocess
import threading
import time
import unittest
import uuid
from unittest.mock import patch

import assemble_config as build
from test_package import BASH, shell_args, text


@unittest.skipUnless(os.name == "nt", "Windows transport")
class Transport(unittest.TestCase):
    def setUp(self):
        self.sid = str(uuid.uuid4())
        self.ns = {"__name__": "test"}
        exec(build.shorten(build.renderer_source()), self.ns)
        self.report = []
        env = patch.dict(os.environ, CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID=self.sid)
        env.start()
        self.addCleanup(env.stop)
        self.command = build.fragment()["statusLine"]["command"]
        self.original = set(threading.enumerate())

    def wait_workers(self):
        limit = time.monotonic() + 2
        for t in set(threading.enumerate()) - self.original:
            t.join(timeout=max(0, limit - time.monotonic()))
        self.assertFalse(set(threading.enumerate()) - self.original)

    def run_shell(self, who=True, payload=None):
        p = subprocess.Popen(
            shell_args(str(BASH), self.command, "read -r _go; "),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            if who is not None:
                self.ns["service"](
                    p.pid if who else os.getpid(),
                    lambda event, **kw: self.report.append((event, kw)),
                )
            raw = json.dumps(
                payload
                or {"session_id": self.sid, "model": {"display_name": "Probe"}, "effort": "low"}
            ).encode("utf-8")
            out, err = p.communicate(b"go\n" + raw, timeout=6)
            self.assertEqual(p.returncode, 0, err[:150])
            self.assertFalse(err[:150])
            self.wait_workers()
            return out
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate(timeout=5)

    def assert_render(self, raw, model, *, protected):
        self.assertTrue(text(raw).startswith(f"[{model}] "), text(raw))
        style = 36 if protected else 2
        self.assertRegex(raw.decode("utf-8").rstrip(), rf" \033\[{style}m[⠀-⣿]\033\[0m$")

    def test_spinner_follows_each_verified_reply_across_recovery(self):
        for listener in (None, True, None, True):
            with self.subTest(listener=listener):
                actual = self.run_shell(who=listener)
                self.assert_render(actual, "Probe · LOW", protected=listener is True)
        self.assertEqual([event for event, _ in self.report], ["served", "served"])

    def test_no_listener_ignores_protection_claim_in_payload(self):
        payload = {"session_id": self.sid, "model": {"display_name": "Probe"}, "protected": True}
        actual = self.run_shell(who=None, payload=payload)
        self.assert_render(actual, "Probe", protected=False)
        self.assertFalse(self.report)

    def test_wrong_client_pid_never_gets_served(self):
        actual = self.run_shell(who=False)
        self.assert_render(actual, "Probe · LOW", protected=False)
        self.assertFalse(self.report)

    def test_mismatched_payload_returns_nothing_from_service(self):
        self.assertFalse(self.run_shell(payload={"session_id": "wrong"}))
        self.assertFalse(self.report)

    def test_large_input_spans_multiple_reads(self):
        actual = self.run_shell(
            payload={"session_id": self.sid, "model": {"display_name": "测试"}, "test": "x" * 65537}
        )
        self.assert_render(actual, "测试", protected=True)
        self.assertEqual([e[0] for e in self.report], ["served"])

    def test_idle_listener_releases_its_workers(self):
        self.ns["service"](os.getpid(), lambda event, **kw: self.fail())
        self.wait_workers()
        self.assertFalse(self.report)

    def test_previous_render_can_still_own_its_pipe(self):
        # The next Bash can start before the previous renderer has finished closing.
        self.ns["service"](os.getpid(), lambda e, **kw: self.report.append((e, kw)))
        self.assert_render(self.run_shell(), "Probe · LOW", protected=True)
        self.assertEqual([r[0] for r in self.report], ["served"])


if __name__ == "__main__":
    unittest.main()
