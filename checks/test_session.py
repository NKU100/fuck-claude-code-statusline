"""Hook gating and detach behavior with mocked Windows APIs."""

import ctypes as c
import json
import os
import tempfile
from pathlib import Path
import time
import unittest
from unittest.mock import patch, Mock
import assemble_config as build
import controller as app
from test_package import BASH, original


class Gate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = build.make(original())
        cls.cmd = cls.data["statusLine"]["command"]
        cls.start = cls.data["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
        cls.tag = cls.start.split(";")[0].split("_")[-1]
        cls.expected = app.sha(cls.cmd)

    def test_shell_configuration_is_not_the_process_identity(self):
        import watchdog

        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "settings.json"
            data = build.make({})
            for env in (None, {"CLAUDE_CODE_GIT_BASH_PATH": "Z:/OtherPC/usr/bin/bash.exe"}):
                if env is not None:
                    data["env"] = env
                f.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(app.loaded(f, self.tag, self.expected), (self.cmd, self.start))
                self.assertTrue(watchdog.enabled(f, self.expected, app.sha(self.start)))

    def test_only_the_exact_status_command_is_eligible(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            self.assertEqual(
                app.loaded(path, self.tag, self.expected),
                (self.cmd, self.start),
            )
            for mode in ("render", "missing", "duplicate", "disabled", "interval"):
                data = json.loads(json.dumps(self.data))
                if mode == "render":
                    data["statusLine"]["command"] += " "
                if mode == "missing":
                    data["hooks"]["SessionStart"].pop()
                if mode == "duplicate":
                    data["hooks"]["SessionStart"] *= 2
                if mode == "disabled":
                    data["disableAllHooks"] = True
                if mode == "interval":
                    data["statusLine"].pop("refreshInterval")
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError, msg=mode):
                    app.loaded(path, self.tag, self.expected)

    def test_unattended_invocations_never_open_a_process(self):
        for mode in (
            {},
            {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "CLAUDE_CODE_SESSION_ATTENDED": "1"},
            {"CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "0"},
        ):
            with (
                patch.dict(os.environ, mode, clear=True),
                patch.object(app, "_open") as op,
                patch.object(app, "_attach") as start,
            ):
                app.entry(self.tag, self.expected)
                op.assert_not_called()
                start.assert_not_called()

    def test_unrelated_hook_or_ambiguous_session_is_ignored(self):
        sid = "12345678-1234-1234-1234-123456789abc"
        for event, name, source, env_id in [
            ("Stop", sid, "startup", sid),
            ("SessionStart", "02345678" + sid[8:], "startup", sid),
            ("SessionStart", sid, "compact", sid),
            ("SessionStart", "invalid", "clear", "invalid"),
        ]:
            info = dict(hook_event_name=event, session_id=name, source=source)
            with (
                patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": env_id}),
                patch.object(app, "_open") as op,
                patch.object(app.json, "load", return_value=info),
            ):
                app.launch(123, ("bar", "baz"))
                op.assert_not_called()

    def test_wrong_hook_never_opens_claude(self):
        info = dict(
            hook_event_name="SessionStart",
            session_id="12345678-1234-1234-1234-123456789abc",
            source="startup",
        )
        with (
            patch.dict(
                os.environ, {"CLAUDE_CODE_SESSION_ID": "12345678-1234-1234-1234-123456789abc"}
            ),
            patch.object(app.json, "load", return_value=info),
            patch.object(app, "_open", return_value=30) as op,
            patch.object(app, "_close") as close,
            patch.object(app, "_parent", side_effect=[456, 789]),
            patch.object(app, "_image", return_value=str(BASH)),
            patch.object(app, "_arguments", return_value=[str(BASH), "-c", "wrong"]),
            patch.object(app.subprocess, "Popen") as run,
        ):
            with self.assertRaisesRegex(ValueError, "ancestry"):
                app.launch(123, ("bar", "baz"))
            op.assert_called_once_with(0x1400, False, 456)
            close.assert_called_once_with(30)
            run.assert_not_called()

    def test_root_age_debugger_and_image_gates(self):
        def creation(seconds):
            def fill(h, stamp, *ignored):
                c.cast(stamp, c.POINTER(c.c_uint64))[0] = (
                    116444736000000000 + time.time_ns() // 100 - seconds * 10000000
                )
                return True

            return fill

        def is_active(h, flag):
            c.cast(flag, c.POINTER(app.W.BOOL))[0] = 1
            return True

        with (
            patch.object(app, "_proc_id", return_value=99),
            patch.object(app, "_image", return_value="claude.exe") as img,
            patch.object(app, "_times", side_effect=creation(5)) as tm,
            patch.object(app, "_debugged", return_value=True) as dbg,
            patch.object(app._winapi, "WaitForSingleObject", return_value=258),
        ):
            app.check_root(42, 99)
            with self.assertRaisesRegex(ValueError, "root"):
                app.check_root(42, 101)
            img.return_value = "other.exe"
            with self.assertRaisesRegex(ValueError, "root"):
                app.check_root(42, 99)
            img.return_value = "claude.exe"
            tm.side_effect = creation(130)
            with self.assertRaisesRegex(ValueError, "age"):
                app.check_root(42, 99)
            tm.side_effect = creation(5)
            dbg.side_effect = is_active
            with self.assertRaisesRegex(ValueError, "busy"):
                app.check_root(42, 99)

    def test_unknown_native_mode_never_set(self):
        with patch.object(app, "_query", return_value=-1), patch.object(app, "_set_info") as st:
            with self.assertRaises(OSError):
                app.follow_children(42)
            st.assert_not_called()

    def test_unconfirmed_child_debug_mode_rejected(self):
        with (
            patch.object(app, "_query", return_value=0) as req,
            patch.object(app, "_set_info", return_value=-1),
        ):
            with self.assertRaises(OSError):
                app.follow_children(42)

    def test_unavailable_pipe_still_releases_the_registered_shell(self):
        app_scope = app.StatusScope(
            str(BASH), self.cmd, "taskkill.exe"
        )
        app_scope.service = Mock(side_effect=OSError("fixture"))
        emit = Mock()
        with (
            patch.object(app, "_parent", return_value=11),
            patch.object(app, "_image", return_value=app_scope.bash),
            patch.object(app, "_arguments", return_value=[app_scope.bash, "-c", self.cmd]),
            patch.object(app_scope, "_register") as register,
        ):
            self.assertTrue(app_scope.created(11, 22, 99, emit))
            register.assert_called_once_with(22, 99)
            self.assertEqual(emit.call_args[0][0], "standalone")


if __name__ == "__main__":
    unittest.main()
