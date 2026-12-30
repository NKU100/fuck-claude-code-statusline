"""Build-time length decisions and safe read-back of generated commands."""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import assemble_config
import launch_checks as checks
from test_package import BASH


class LaunchChecks(unittest.TestCase):
    def test_only_the_field_itself_can_trigger_the_windows_build_error(self):
        part = assemble_config.fragment()
        # The final scalar takes two UTF-16 units. Quotes add more on a typical launch.
        part["statusLine"]["command"] = '"' * 32_764 + "\U0001f331"
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "Git/usr/bin/bash.exe"
            with patch.object(checks, "git_bash_path", return_value=missing), redirect_stderr(io.StringIO()):
                checks.check_launches(part)
        part["statusLine"]["command"] += "x"
        with self.assertRaisesRegex(ValueError, "statusLine.command.*32767"):
            checks.check_launches(part)
        part["statusLine"]["command"] = "true"
        part["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "x" * 32_767
        with self.assertRaisesRegex(ValueError, "SessionStart.*32767"):
            checks.check_launches(part)

    def test_quoted_launch_estimate_only_warns(self):
        errors = io.StringIO()
        with tempfile.TemporaryDirectory() as d, redirect_stderr(errors):
            checks._check_shell(Path(d) / "bash.exe", "direct", [("entry", ' "' * 12_000)])
        self.assertIn("entry", errors.getvalue())
        self.assertIn("estimated", errors.getvalue())
        self.assertIn("32766", errors.getvalue())

    def test_inaccessible_shell_is_unverified(self):
        errors = io.StringIO()
        with patch.object(Path, "is_file", side_effect=PermissionError), redirect_stderr(errors):
            checks._check_shell(Path("bash.exe"), "direct", [("entry", "true")])
        self.assertIn("unverified", errors.getvalue())

    def test_one_failed_read_back_does_not_hide_the_remaining_command(self):
        items = (("first", "x" * 22_000), ("second", "true"))
        responses = [
            (checks.SAMPLE.encode(), []),
            subprocess.TimeoutExpired(["private"], 3),
            (checks.READ_BACK.encode(), [b"true"]),
        ]
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(checks, "_probe", side_effect=responses),
            redirect_stdout(out), redirect_stderr(err),
        ):
            checks._check_shell(Path(sys.executable), "direct", items)
        self.assertIn("first", err.getvalue())
        self.assertNotIn("private", err.getvalue())
        self.assertIn("1/2 commands intact", out.getvalue())

    @unittest.skipUnless(os.name == "nt", "requires Windows subprocess flags")
    def test_probe_failures_warn_without_disclosing_the_payload(self):
        secret = "private-command-content"
        for failure in (
            OSError(secret),
            subprocess.TimeoutExpired([secret], 3),
            subprocess.CompletedProcess([], 1, b"", secret.encode()),
            subprocess.CompletedProcess([], 0, b"unexpected\0", b""),
        ):
            errors = io.StringIO()
            with (
                self.subTest(failure=type(failure).__name__),
                patch.object(subprocess, "run", side_effect=[failure]),
                redirect_stdout(io.StringIO()),
                redirect_stderr(errors),
            ):
                checks._check_shell(Path(sys.executable), "direct", [("entry", secret)])
                self.assertIn("unverified", errors.getvalue())
                self.assertNotIn(secret, errors.getvalue())


@unittest.skipUnless(os.name == "nt" and BASH.is_file(), "requires Git for Windows")
class RealBashCheck(unittest.TestCase):
    def test_oversized_probe_skips_only_the_affected_command(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            checks._check_shell(BASH, "direct", (("first", "x" * 32_766), ("second", "echo ok")))
        self.assertIn("first unverified", err.getvalue())
        self.assertIn("1/2 commands intact", out.getvalue())

    def test_probe_treats_both_commands_as_data_and_ignores_bash_env(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "unexpected"
            script = f'printf unsafe > "{marker.as_posix()}"'
            startup = Path(d) / "startup.sh"
            startup.write_text(script + "\n", encoding="utf-8")
            items = (("one", script), ("two", f'echo "$({script})"'))
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, BASH_ENV=str(startup), MSYS="noglob"),
                redirect_stdout(out), redirect_stderr(err),
            ):
                checks._check_shell(BASH, "direct", items)
            self.assertFalse(marker.exists())
            self.assertEqual(err.getvalue(), "")
            self.assertIn("2/2 commands intact", out.getvalue())

    def test_combined_probe_overflow_still_checks_each_command(self):
        # Each argument fits Windows alone. Sending them together would fail before Bash runs.
        items = (("first", "echo " + "a" * 17_000), ("second", "echo " + "b" * 17_000))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            checks._check_shell(BASH, "direct", items)
        self.assertNotIn("unverified", err.getvalue())
        if "8186 of 12000" in out.getvalue():
            self.assertIn("truncated first", err.getvalue())
            self.assertIn("truncated second", err.getvalue())
        self.assertIn("/2 commands intact", out.getvalue())
