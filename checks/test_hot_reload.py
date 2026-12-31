"""Exercise compatible updates without opening or attaching to a Claude process."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import assemble_config as build
import controller as app
import watchdog
from test_auto import BASH, SHIM, KILL
from test_stream import commands, python_entry


class Packages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.first = build.fragment()
        cls.line, cls.hook = commands(cls.first)
        original = build.module_text

        def revised(name):
            text = original(name)
            return text + "\nREVISION = 2" if name == "controller.py" else text

        with patch.object(build, "module_text", side_effect=revised):
            cls.second = build.fragment(build.renderer_source() + "\nLABEL = 'updated'")
        cls.new_line, cls.new_hook = commands(cls.second)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"

    def read(self, obj, old=None):
        self.path.write_text(json.dumps(obj), encoding="utf-8")
        line, hook = commands(old or self.first)
        return watchdog.enabled(self.path, build.sha(line), build.sha(hook), hook)

    def test_pair_can_move_in_both_directions_without_running_shell_code(self):
        self.assertNotEqual(self.hook, self.new_hook)
        for old, new in [(self.first, self.second), (self.second, self.first),
                         (self.first, self.first)]:
            line, hook = commands(new)
            self.assertEqual(self.read(new, old), (hook, build.sha(line), build.sha(hook), line))

    def test_plain_and_short_names_can_handoff_in_either_direction(self):
        with patch.object(build, "shorten", side_effect=lambda source: source):
            plain = build.fragment()
        self.assertNotEqual(commands(plain), commands(self.first))
        for old, new in ((plain, self.first), (self.first, plain)):
            line, hook = commands(new)
            self.assertEqual(self.read(new, old), (hook, build.sha(line), build.sha(hook), line))

    def test_mixed_or_ambiguous_pairs_are_pending(self):
        for obj in (dict(self.first, hooks=self.second["hooks"]),
                    dict(self.second, hooks=self.first["hooks"]),
                    dict(self.second, hooks={"SessionStart": self.second["hooks"]["SessionStart"] * 2})):
            self.assertIsNone(self.read(obj))
        self.path.write_bytes(b'{"statusLine":')
        self.assertIsNone(watchdog.enabled(self.path, build.sha(self.line), build.sha(self.hook),
                                           self.hook))
        self.assertTrue(self.read(self.second))

    def test_startup_rejects_a_second_managed_version(self):
        both = self.first["hooks"]["SessionStart"] + self.second["hooks"]["SessionStart"]
        self.assertIsNone(self.read(dict(self.first, hooks={"SessionStart": both})))
        tag = self.line.split(";", 1)[0].split("_")[-1]
        with self.assertRaisesRegex(ValueError, "hook"):
            app.loaded(self.path, tag, build.sha(self.line))

    def test_modified_shell_digest_bootstrap_or_protocol_cannot_switch(self):
        for before, after in [
            ('"$OS"', '"unexpected"'), ('blob=base64.b85decode("', 'blob=base64.b85decode("00000'),
            (';digest="', ';digest="1'), (';expected="', ';expected="1'),
            ("abi=0x", "abi=0x0"), ("exec(zlib.", "print(zlib."),
            (";cut=", ";cut=0"), (";cut=", ";cut=1+"),
        ]:
            with self.subTest(field=before):
                obj = copy.deepcopy(self.second)
                hook = obj["hooks"]["SessionStart"][0]["hooks"][0]
                hook["command"] = self.new_hook.replace(before, after, 1)
                self.assertNotEqual(hook["command"], self.new_hook)
                self.assertIsNone(self.read(obj))
        obj = copy.deepcopy(self.second)
        obj["statusLine"]["command"] += " "
        self.assertIsNone(self.read(obj))

    def test_incompatible_watchdog_bootstrap_or_pipe_requires_a_new_session(self):
        original = build.module_text
        for module in ("watchdog.py", "bootstrap.py"):
            def change(name):
                return original(name) + ("\nOTHER = 1" if name == module else "")

            with self.subTest(module=module), patch.object(build, "module_text", side_effect=change):
                self.assertIsNone(self.read(build.fragment()))
        with patch.object(build, "REQUEST", build.REQUEST + "\n:"):
            self.assertIsNone(self.read(build.fragment()))

    def test_explicit_withdrawal_is_distinct_from_an_incomplete_update(self):
        for obj in ({}, dict(self.first, disableAllHooks=True), dict(self.first, hooks={}),
                    dict(self.first, statusLine=dict(self.first["statusLine"], refreshInterval=2)),
                    dict(self.first, statusLine=dict(self.first["statusLine"], command="echo ok"))):
            self.assertIs(self.read(obj), False)

    def test_waiter_rebuilds_the_worker_and_keeps_the_same_handles(self):
        # Exercise main and supervise together. Use real paired settings and
        # substitute kernel calls so the test never opens a process.
        self.read(self.first)
        argv = ["-c", "11", "22", self.hook, str(self.path), build.sha(self.line),
                build.sha(self.hook), "333", BASH]
        kernel = Mock(WAIT_TIMEOUT=258, WAIT_OBJECT_0=0, INFINITE=-1)
        kernel.WaitForSingleObject.return_value = 258
        kernel.WaitForMultipleObjects.return_value = 1
        kernel.CreateProcess.side_effect = [(41, 51, 0, 0), (42, 52, 0, 0), (43, 53, 0, 0)]

        def finished(worker):
            if worker == 41:
                self.read(self.second)
                return 74
            if worker == 42:
                self.read(self.first, self.second)
                return 99  # Crash during a pending rollback.
            self.read(dict(self.first, disableAllHooks=True))
            return 74

        kernel.GetExitCodeProcess.side_effect = finished
        with (patch.object(watchdog, "w", kernel), patch.object(sys, "argv", argv),
              patch.object(watchdog.os, "set_handle_inheritable")):
            watchdog.main()
        calls = kernel.CreateProcess.call_args_list
        self.assertEqual(len(calls), 3)
        for call, hook in zip(calls, (self.hook, self.new_hook, self.hook)):
            expected = [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", python_entry(hook),
                        "watch", "11", build.sha(hook), "333", "22", BASH]
            self.assertEqual(call.args[1], subprocess.list2cmdline(expected))
            self.assertEqual(call.args[-1].lpAttributeList, {"handle_list": [11, 22]})
        closed = [call.args[0] for call in kernel.CloseHandle.call_args_list]
        self.assertCountEqual(closed, [11, 22, 41, 42, 43, 51, 52, 53])


class Bridge(unittest.TestCase):
    old = ": ccs_12345678901234567890; echo A"
    new = ": ccs_12345678901234567891; echo B"

    def setUp(self):
        self.scope = app.StatusScope(BASH, self.old, KILL)
        self.scope.current = Mock(return_value=self.new)

    def register(self, pid, command, shell=BASH, parent=12):
        with (
            patch.object(app, "_parent", return_value=parent),
            patch.object(app, "_image", return_value=shell),
            patch.object(app, "_arguments", return_value=[shell, "-c", command]),
            patch.object(app, "_open", return_value=pid),
            patch.object(app, "_same_object", return_value=True),
            patch.object(app, "_new_job", return_value=pid + 100),
            patch.object(app, "_join_job", return_value=True),
        ):
            self.scope.created(12, pid, pid, Mock())
        return pid in self.scope.active

    def exit(self, pid, code=0):
        with patch.object(app._winapi, "GetExitCodeProcess", return_value=code):
            self.scope.exited(pid)

    def test_only_the_exact_previously_verified_bash_can_start_a_handoff(self):
        self.assertTrue(self.register(1, self.old))
        self.assertFalse(self.register(2, "echo other"))
        self.assertFalse(self.register(3, self.new, parent=13))
        self.assertFalse(self.register(4, self.new, shell=r"Z:\other\bash.exe"))
        self.scope.current.assert_not_called()
        self.assertFalse(self.register(5, self.new + " "))
        self.scope.current.return_value = None
        self.assertFalse(self.register(6, self.new))
        self.assertEqual(self.scope.command, self.old)
        self.scope.current.return_value = self.new
        self.assertTrue(self.register(7, self.new, SHIM))
        self.assertEqual(self.scope.command, self.new)
        self.assertFalse(self.register(8, self.old))
        self.assertFalse(self.scope.handoff())

    def test_cancelled_and_out_of_order_renders_cannot_release_the_worker(self):
        self.assertTrue(self.register(1, self.old))
        self.assertTrue(self.register(2, self.new))
        self.assertTrue(self.register(3, self.new))
        self.exit(3, 1)
        self.exit(2)
        self.exit(1)
        self.assertFalse(self.scope.handoff())
        self.assertTrue(self.register(4, self.new))
        self.exit(4)
        self.assertTrue(self.scope.handoff())
        with patch.object(app, "emit") as report, self.assertRaises(SystemExit) as exit_code:
            app.dispatch(12, 13, self.scope)
        self.assertEqual(exit_code.exception.code, 74)
        report.assert_called_once_with("handoff")

    def test_unknown_exit_status_keeps_protection_until_a_success(self):
        self.register(1, self.new)
        with patch.object(app._winapi, "GetExitCodeProcess", side_effect=OSError):
            self.scope.exited(1)
        self.assertFalse(self.scope.handoff())
        self.register(2, self.new)
        self.exit(2)
        self.assertTrue(self.scope.handoff())

    def test_changed_file_at_release_does_not_trigger_reads_on_every_debug_event(self):
        self.register(1, self.new)
        self.exit(1)
        self.scope.current.reset_mock()
        self.scope.current.return_value = None
        for _ in range(10):
            self.assertFalse(self.scope.handoff())
        self.scope.current.assert_called_once_with()
        self.scope.current.return_value = self.new
        self.register(2, self.new)
        self.exit(2)
        self.assertTrue(self.scope.handoff())

    def test_wait_for_old_renders_and_allow_reverting_a_pending_package(self):
        self.register(1, self.old)
        self.register(2, self.new, SHIM)
        self.exit(2)
        self.assertFalse(self.scope.handoff())
        self.scope.current.return_value = self.old
        self.exit(1)
        self.assertFalse(self.scope.handoff())
        self.assertTrue(self.register(3, self.old))
        self.exit(3)
        self.assertFalse(self.scope.handoff())


if __name__ == "__main__":
    unittest.main()
