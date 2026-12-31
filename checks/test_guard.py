"""Executable Windows supervision tests using only private synthetic roots."""

import _winapi as w
import base64
import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import assemble_config as build
import controller as app
from test_package import original, render

HERE = Path(__file__).resolve().parent


def guard(case):
    import watchdog

    case.assertEqual(Path(watchdog.__file__).resolve(), build.ROOT / "watchdog.py")
    return watchdog


class Package(unittest.TestCase):
    def test_original_shell_fast_path(self):
        part = build.fragment()
        status = part["statusLine"]["command"]
        self.assertIn(build.REQUEST, status)
        self.assertLess(status.index(build.REQUEST), status.index("command -v python"))
        self.assertEqual(part["statusLine"]["refreshInterval"], 1)

    def test_missing_or_mismatched_renderer_never_loads_the_controller(self):
        data = build.make(original())
        cmd = data["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
        with tempfile.TemporaryDirectory(dir=HERE) as td:
            path = Path(td) / "settings.json"
            with patch.dict(
                os.environ,
                {
                    "CLAUDE_CONFIG_DIR": td,
                    "CLAUDE_CODE_ENTRYPOINT": "cli",
                    # Isolate Python diagnostics without changing the Windows
                    # TEMP and TMP paths that Git Bash uses for its /tmp mount.
                    "TMPDIR": td,
                    "CLAUDE_STATUSLINE_DIAGNOSTICS": "1",
                    "CLAUDE_CODE_SESSION_ATTENDED": "1",
                    "CLAUDE_PID": "0",
                    "CLAUDE_CODE_SESSION_ID": "test",
                },
            ):
                status = data["statusLine"]["command"]
                for content in ["", status[:-7], status + "A"]:
                    data["statusLine"]["command"] = content
                    path.write_text(json.dumps(data), encoding="utf8")
                    p = render(cmd, b"{}", True)
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))
                    self.assertFalse(list(Path(td).glob("cc-status-*")))
                data["statusLine"]["command"] = status
                path.write_text(json.dumps(data), encoding="utf8")
                p = render(cmd, b"{}", True)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))
                self.assertEqual(len(list(Path(td).glob("cc-status-*"))), 1)

    def test_same_payload_but_changed_bash_and_changed_binary_tail(self):
        data = build.make(original())
        cmd = data["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
        status = data["statusLine"]["command"]
        changed = status.replace("then\n", "then \n", 1)
        self.assertNotEqual(changed, status)
        self.assertEqual(changed.split(build.FLAGS)[1], status.split(build.FLAGS)[1])
        tag = status.split(";", 1)[0].split("_")[-1]
        encoded = cmd.split('blob=base64.b85decode("', 1)[1].split('"', 1)[0]
        payload = bytearray(base64.b85decode(encoded))
        payload[0] ^= 1
        corrupt = cmd.replace(encoded, base64.b85encode(payload).decode("ascii"))
        self.assertNotEqual(corrupt, cmd)
        with tempfile.TemporaryDirectory(dir=HERE) as td:
            path = Path(td) / "settings.json"
            env = dict(
                CLAUDE_CONFIG_DIR=td,
                TMPDIR=td,
                CLAUDE_CODE_ENTRYPOINT="cli",
                CLAUDE_STATUSLINE_DIAGNOSTICS="1",
                CLAUDE_CODE_SESSION_ATTENDED="1",
                CLAUDE_PID="0",
                CLAUDE_CODE_SESSION_ID="test",
            )
            with patch.dict(os.environ, env):
                for name, line, hook in [
                    ("shell", changed, cmd),
                    ("body", status, corrupt),
                    ("original", status, cmd),
                ]:
                    with self.subTest(name):
                        data["statusLine"]["command"] = line
                        path.write_text(json.dumps(data), encoding="utf8")
                        if name == "shell":
                            with self.assertRaisesRegex(ValueError, "renderer"):
                                app.loaded(path, tag, build.sha(status))
                            self.assertFalse(
                                guard(self).enabled(
                                    path,
                                    build.sha(status),
                                    build.sha(cmd),
                                )
                            )
                        p = render(hook, b"{}", True)
                        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))
                        self.assertEqual(
                            len(list(Path(td).glob("cc-status-*"))), int(name == "original")
                        )


class Identity(unittest.TestCase):
    def test_old_root_only_eligible_when_exactly_pinned_at_launch(self):
        self.assertTrue(hasattr(app, "check_pinned"))
        stamp = 116444736000000000 + time.time_ns() // 100 - 7200 * 10_000_000

        def birth(handle, p, *_):
            c.cast(p, c.POINTER(c.c_uint64))[0] = stamp
            return True

        with (
            patch.object(app, "_proc_id", return_value=42),
            patch.object(app, "_image", return_value="claude.exe"),
            patch.object(app, "_times", side_effect=birth),
            patch.object(app, "_debugged", return_value=True),
            patch.object(w, "WaitForSingleObject", return_value=258) as state,
        ):
            with self.assertRaisesRegex(ValueError, "age"):
                app.check_root(17, 42)
            app.check_pinned(17, 42, stamp)
            with self.assertRaises(ValueError):
                app.check_pinned(17, 42, stamp - 1)
            with self.assertRaises(ValueError):
                app.check_pinned(17, 41, stamp)
            state.return_value = 0
            with self.assertRaises(ValueError):
                app.check_pinned(17, 42, stamp)

    def test_single_guard_for_same_pid_and_creation_time(self):
        self.assertTrue(hasattr(app, "claim"))
        stamp = time.time_ns()
        first = app.claim(os.getpid(), stamp)
        self.assertTrue(first)
        try:
            self.assertFalse(app.claim(os.getpid(), stamp))
            second = app.claim(os.getpid(), stamp + 1)
            self.assertTrue(second)
            app._close(second)
        finally:
            app._close(first)
        again = app.claim(os.getpid(), stamp)
        self.assertTrue(again)
        app._close(again)


class Supervision(unittest.TestCase):
    def execute(self, exits, delays=(0, 10, 20), stable=60, allowed=lambda: True):
        mod = guard(self)
        command = [sys.executable, "-I", "-S", "-B", "-c"]
        opts = dict(
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        root = subprocess.Popen(command + ["import sys;sys.stdin.buffer.read(1)"], **opts)
        starts = []

        def launch():
            i = len(starts)
            starts.append(time.monotonic())
            if i >= len(exits):
                self.fail("excessive restarts")
            code = exits[i]
            if code == "fail":
                raise OSError("simulated process creation failure")
            if code == "end":
                root.stdin.close()
                root.wait(2)
                code = 8
            if code in ("stable", "stable_handoff"):
                status = 74 if code == "stable_handoff" else 4
                script = f"import time;time.sleep(.35);raise SystemExit({status})"
            else:
                script = "import os;os._exit(" + str(code) + ")"
            hp, ht, _, _ = w.CreateProcess(
                sys.executable,
                subprocess.list2cmdline(command + [script]),
                None,
                None,
                False,
                subprocess.CREATE_NO_WINDOW,
                None,
                None,
                subprocess.STARTUPINFO(),
            )
            w.CloseHandle(ht)
            return hp

        try:
            mod.supervise(int(root._handle), launch, allowed, delays, stable)
            self.assertEqual(root.poll() is not None, "end" in exits)
            self.assertEqual(len(starts), len(exits))
            return starts
        finally:
            root.stdin.close()
            root.wait(timeout=3)

    def test_crash_restarted_and_intentional_exit_stops(self):
        self.execute([3, 73])

    def test_zero_without_planned_shutdown_is_unexpected(self):
        self.execute([0, 73])

    def test_delays_and_attempt_limit(self):
        t = self.execute([3, 4, 5, 6], (0, 120, 280))
        self.assertGreaterEqual(t[2] - t[1], 0.115)
        self.assertGreaterEqual(t[3] - t[2], 0.274)

    def test_creation_failure_is_also_bounded(self):
        self.execute(["fail"] * 4)

    def test_stop_if_root_ends(self):
        self.execute(["end"])

    def test_withdrawal_suppresses_relaunch(self):
        self.execute([4], allowed=lambda: False)

    def test_stable_worker_resets_retry_budget(self):
        self.execute([3, "stable", 73], delays=(0,), stable=0.24)
        self.execute([3, "stable_handoff", 4, 73], delays=(0,), stable=0.24)

    def test_handoffs_revalidate_without_using_the_crash_budget(self):
        checks = Mock(return_value=True)
        self.execute([74, 74, 4, 73], delays=(0,), allowed=checks)
        self.assertEqual(checks.call_count, 3)
        self.execute([74], allowed=lambda: False)

    def test_matching_current_installation_for_recovery(self):
        mod = guard(self)
        obj = build.make(original())
        cmd = obj["statusLine"]["command"]
        hook = obj["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            p = Path(d) / "settings.json"
            a = (p, build.sha(cmd), build.sha(hook))
            self.assertFalse(mod.enabled(*a))
            p.write_bytes(b"{")
            self.assertFalse(mod.enabled(*a))
            for key in (
                "ok",
                "shell",
                "removed",
                "status",
                "disabled",
                "interval",
                "duplicate",
                "unrelated",
            ):
                v = json.loads(json.dumps(obj))
                if key == "shell":
                    v["env"]["CLAUDE_CODE_GIT_BASH_PATH"] = "Z:/AnotherPC/usr/bin/bash.exe"
                if key == "removed":
                    v["hooks"]["SessionStart"].pop()
                if key == "status":
                    v["statusLine"]["command"] += " "
                if key == "disabled":
                    v["disableAllHooks"] = True
                if key == "interval":
                    v["statusLine"]["refreshInterval"] = 2
                if key == "duplicate":
                    v["hooks"]["SessionStart"] *= 2
                if key == "unrelated":
                    v["theme"] = "dark"
                p.write_text(json.dumps(v), encoding="utf8")
                self.assertEqual(mod.enabled(*a), key in ("ok", "shell", "unrelated"), key)


if __name__ == "__main__":
    unittest.main()
