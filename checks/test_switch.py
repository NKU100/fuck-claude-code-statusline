"""Real Windows session handoff, using synthetic, test-owned kernel objects."""

import os
import time
import uuid
import unittest
import _winapi as win
from pathlib import Path

import assemble_config as build
import controller as app


class Handoff(unittest.TestCase):
    def test_clear_can_refresh_an_existing_binding(self):
        start = build.fragment()["hooks"]["SessionStart"][0]
        self.assertRegex("clear", start["matcher"])

    def test_refresh_reaches_worker_and_its_replacement_without_another_owner(self):
        pid = os.getpid()
        stamp = time.time_ns()
        first, second, third = [str(uuid.uuid4()) for _ in range(3)]
        tag = app.sha("example")
        h = app.claim(pid, stamp, binding=(tag, first))
        self.addCleanup(app._close, h)
        self.assertIsNotNone(h)
        with app.session_view(h) as value:
            self.assertEqual(value(), first)
            self.assertIsNone(app.claim(pid, stamp, binding=(tag, second)))
            self.assertEqual(value(), second)
            with self.assertRaises(ValueError):
                app.claim(pid, stamp, binding=(app.sha("different"), third))
            self.assertEqual(value(), second)
        app.claim(pid, stamp, h)
        with app.session_view(h) as value:
            self.assertEqual(value(), second)
            other = app.claim(pid, stamp + 1, binding=(tag, third))
            self.addCleanup(app._close, other)
            with self.assertRaises(ValueError):
                app.claim(pid, stamp, other)
            self.assertEqual(value(), second)
        with app.session_view(other) as value:
            self.assertEqual(value(), third)

    def test_admission_requires_a_matching_local_pty_and_job(self):
        base = Path(r"C:\isolated\.claude")
        exe = r"C:\Programs\claude.exe"
        job = base / "jobs" / "1f234abc"
        args = [
            exe,
            "--bg-pty-host",
            r"\\.\pipe\cc-daemon-88-pty-1f234abc",
            "--session-id",
            "sample",
        ]
        self.assertTrue(app.background_job(base, job, args))
        for bad in ([], args[:2], [exe, "--other", args[2]], [exe, args[1], args[2][:-1] + "0"]):
            self.assertFalse(app.background_job(base, job, bad))
        for bad in (
            Path("jobs") / job.name,
            base / "x" / job.name,
            base / "jobs" / "not-a-job",
            job / "tmp",
        ):
            self.assertFalse(app.background_job(base, bad, args))

    def test_partial_and_malformed_updates_do_not_supply_a_session(self):
        pid, birth = os.getpid(), time.time_ns()
        first = str(uuid.uuid4())
        tag = app.sha("original")
        h = app.claim(pid, birth, binding=(tag, first))
        self.addCleanup(app._close, h)
        with app.session_view(h) as value:
            for bad in ("", "../other", "x" * 36, first + "1"):
                with self.assertRaises(ValueError):
                    app.claim(pid, birth, binding=(tag, bad))
                self.assertEqual(value(), first)
            addr = win.MapViewOfFile(h, win.FILE_MAP_WRITE, 0, 0, 136)
            try:
                app.C.memmove(addr + 64, str(uuid.uuid4()).encode(), 36)
                self.assertIsNone(value())
            finally:
                win.UnmapViewOfFile(addr)
            second = str(uuid.uuid4())
            app.claim(pid, birth, binding=(tag, second))
            self.assertEqual(value(), second)

    def test_repeated_updates_release_transient_handles(self):
        def count():
            n = app.W.DWORD()
            self.assertTrue(app.K32.GetProcessHandleCount(app.W.HANDLE(-1), app.C.byref(n)))
            return n.value

        pid, birth = os.getpid(), time.time_ns()
        tag = app.sha("stable")
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        h = app.claim(pid, birth, binding=(tag, first))
        with app.session_view(h) as value:
            before = count()
            for i in range(1000):
                sid = first if i % 2 else second
                self.assertIsNone(app.claim(pid, birth, binding=(tag, sid)))
                self.assertEqual(value(), sid)
            self.assertLessEqual(count(), before + 1)
        app._close(h)
        fresh = app.claim(pid, birth, binding=(tag, second))
        self.assertTrue(fresh)
        app._close(fresh)


if __name__ == "__main__":
    unittest.main()
