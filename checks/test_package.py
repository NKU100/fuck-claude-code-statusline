import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from launch_checks import git_bash_path


HERE = Path(__file__).resolve().parent
BASH = git_bash_path()


def module(case):
    case.assertIsNotNone(importlib.util.find_spec("assemble_config"), "settings builder missing")
    import assemble_config

    return assemble_config


def original():
    return {
        "env": {"EXISTING": "local-sentinel-private-value"},
        "hooks": {
            "PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "true"}]}],
            "SessionStart": [
                {"matcher": "startup", "hooks": [{"type": "command", "command": "echo hello"}]}
            ],
        },
        "permissions": {"allow": ["Read"]},
        "statusLine": {
            "type": "command",
            "command": "echo old",
            "refreshInterval": 2,
            "padding": 2,
        },
    }


def raw_render(src, payload):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", src],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=5,
    )


def text(val):
    return re.sub(r"\x1b\[[0-9;]*m", "", val.decode("utf-8")).strip()


def shell_args(shell, cmd, setup=""):
    # Keep test-only setup out of the argument whose length Git Bash limits.
    if setup:
        return [shell, "-c", setup + 'eval "$1"', "test", cmd]
    return [shell, "-c", cmd]


def render(cmd, payload, windows, setup=""):
    if os.name == "nt" and not BASH.is_file():
        raise unittest.SkipTest("Git Bash unavailable")
    shell = str(BASH) if os.name == "nt" else "/bin/bash"
    env = {**os.environ, "OS": ("Windows_NT" if windows else "Darwin")}
    return subprocess.run(
        shell_args(shell, cmd, setup),
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=6,
        env=env,
    )


class Package(unittest.TestCase):
    def test_custom_git_bash_for_offline_checks(self):
        from unittest.mock import patch

        import tempfile

        with tempfile.TemporaryDirectory() as d:
            git = Path(d) / "custom"
            bash = git / "usr/bin/bash.exe"
            bash.parent.mkdir(parents=True)
            bash.touch()
            for sub in ("cmd", "bin", "ucrt64/bin", "mingw64/bin"):
                with self.subTest(sub=sub), patch("shutil.which", return_value=str(git / sub / "git.exe")):
                    self.assertEqual(git_bash_path(), bash)

    def test_preserves_other_user_settings_and_hooks_on_repeat(self):
        mod = module(self)
        old = original()
        snapshot = copy.deepcopy(old)
        new = mod.make(old)
        self.assertEqual(old, snapshot)
        self.assertEqual(new["env"], old["env"])
        self.assertEqual(new["permissions"], old["permissions"])
        self.assertEqual(new["hooks"]["PreToolUse"], old["hooks"]["PreToolUse"])
        self.assertEqual(new["hooks"]["SessionStart"][0], old["hooks"]["SessionStart"][0])
        self.assertEqual(len(new["hooks"]["SessionStart"]), 2)
        self.assertEqual(new["statusLine"]["padding"], 2)
        self.assertEqual(new["statusLine"]["refreshInterval"], 1)
        self.assertEqual(mod.make(new), new)
        self.assertNotIn("local-sentinel-private-value", json.dumps(mod.fragment()))

    def test_changing_the_render_source_updates_matching_hook_only_once(self):
        mod = module(self)
        v1 = mod.make(original())
        v2 = mod.make(v1, renderer=mod.renderer_source() + "\nTEST_FORMAT = 1\n")
        self.assertNotEqual(v1["statusLine"]["command"], v2["statusLine"]["command"])
        self.assertNotEqual(v1["hooks"]["SessionStart"][-1], v2["hooks"]["SessionStart"][-1])
        self.assertEqual(len(v2["hooks"]["SessionStart"]), 2)
        self.assertEqual(v1["hooks"]["SessionStart"][0], v2["hooks"]["SessionStart"][0])

    def test_windows_protection_changes_only_the_spinner_style(self):
        from unittest.mock import patch

        mod = module(self)
        payload = {"model": {"display_name": "Probe"}, "protected": True}
        for source in (mod.renderer_source(), mod.shorten(mod.renderer_source())):
            ns = {"__name__": "fixture"}
            exec(source, ns)
            for tick, frame in enumerate("⠋⠛⠙⠸⢰⣰⣠⣤⣄⡆⠇⠏"):
                with patch.object(sys, "platform", "win32"), patch("time.time", return_value=tick):
                    plain = ns["render"](payload)
                    verified = ns["render"](payload, protected=True)
                self.assertTrue(plain.startswith("\033[36m[Probe]"))
                body, _, spinner = plain.rpartition(" ")
                self.assertEqual(spinner, f"\033[2m{frame}\033[0m")
                self.assertEqual(verified, f"{body} \033[36m{frame}\033[0m")

    def test_non_windows_standalone_spinner_stays_cyan(self):
        from unittest.mock import patch

        mod = module(self)
        for source in (mod.renderer_source(), mod.shorten(mod.renderer_source())):
            ns = {"__name__": "fixture"}
            exec(source, ns)
            for platform in ("darwin", "linux"):
                with patch.object(sys, "platform", platform), patch("time.time", return_value=3):
                    line = ns["render"]({"model": {"display_name": "Probe"}})
                self.assertTrue(line.startswith("\033[36m[Probe]"))
                self.assertTrue(line.endswith(" \033[36m⠸\033[0m"), line)

    def test_cross_platform_renderer_cost_usage_duration(self):
        mod = module(self)
        raw = (HERE.parent / "examples" / "status.json").read_bytes()
        cmd = mod.fragment()["statusLine"]["command"]
        for p in [raw_render(mod.renderer_source(), raw), render(cmd, raw, os.name == "nt")]:
            self.assertEqual(p.returncode, 0, p.stderr[:200])
            self.assertRegex(
                text(p.stdout),
                r"^\[My Model · HIGH\] 75K/200K\(38%\) \| ↑110K ↓3K ⚡60K\(80%\) \$0\.50 \| \+35/-2 \| 20m25s [⠀-⣿]$",
            )

    def test_string_effort_missing_fields_and_control_codes(self):
        mod = module(self)
        payload = {
            "model": {"display_name": "调试\x1b\n样例"},
            "effort": "low",
            "context_window": {"used_percentage": 101},
            "cost": {"total_duration_ms": 3601000},
        }
        p = raw_render(mod.renderer_source(), json.dumps(payload).encode())
        self.assertEqual(p.returncode, 0, p.stderr)
        clean = text(p.stdout)
        self.assertEqual(len(clean.splitlines()), 1)
        self.assertNotIn("\x1b", clean)
        self.assertIn("LOW", clean)
        self.assertIn("0K/0K(100%)", clean)
        self.assertIn("1h00m01s", clean)
        self.assertIn("0K/0K(0%)", text(raw_render(mod.renderer_source(), b"{}").stdout))

    def test_bad_input_fails_quietly(self):
        mod = module(self)
        for data in [b"", b"not json", b"[]", b"null"]:
            p = raw_render(mod.renderer_source(), data)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))

    def test_stalled_stdin_is_bounded(self):
        mod = module(self)
        p = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-c", mod.renderer_source()],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            self.assertEqual(p.wait(timeout=4), 0)
            self.assertEqual(p.stdout.read(), b"")
        finally:
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=3)

    def test_non_windows_startup_hook_is_silent(self):
        mod = module(self)
        cmd = mod.fragment()["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        p = render(cmd, b'{"hook_event_name":"SessionStart","source":"startup"}', False)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))

    def test_posix_shell_dispatches_python3_without_loading_windows_modules(self):
        mod = module(self)
        cmd = mod.fragment()["statusLine"]["command"]
        alias = 'python3() { python "$@"; }; ' if os.name == "nt" else ""
        shell = str(BASH.with_name("sh.exe")) if os.name == "nt" else "/bin/sh"
        p = subprocess.run(
            shell_args(shell, cmd, alias),
            input=b'{"effort":"low","model":{"display_name":"Portable"},"protected":true}',
            capture_output=True,
            timeout=5,
            env={**os.environ, "OS": "Darwin"},
        )
        self.assertEqual(p.returncode, 0, p.stderr[:210])
        self.assertTrue(text(p.stdout).startswith("[Portable · LOW] 0K/0K(0%)"))
        if sys.platform != "win32":
            self.assertRegex(p.stdout.decode("utf-8").rstrip(), r" \033\[36m[⠀-⣿]\033\[0m$")

    def test_windows_launcher_fallback_and_no_python(self):
        part = module(self).fragment()
        status = part["statusLine"]["command"]
        hook = part["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        setup = "unset CLAUDE_PID CLAUDE_CODE_SESSION_ID; PATH=/no-such-ccsl-bin; "
        fallback = 'py() { printf "%s %s %s" "$1" "$2" "$MSYS2_ARG_CONV_EXCL"; }; '
        for command in status, hook:
            with self.subTest(entry=command.split(";", 1)[0]):
                p = render(command, b"{}", True, setup + fallback)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"-3 -I *", b""))
                p = render(command, b"{}", True, setup)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))

    def test_untrusted_hook_call_cannot_attach(self):
        mod = module(self)
        hook = mod.fragment()["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        p = render(
            hook,
            b'{"hook_event_name":"SessionStart","source":"startup","session_id":"wrong"}',
            True,
        )
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))

    def test_both_shell_commands_fit_and_parse(self):
        mod = module(self)
        fragment = mod.fragment()
        for c in [
            fragment["statusLine"]["command"],
            fragment["hooks"]["SessionStart"][0]["hooks"][0]["command"],
        ]:
            if os.name == "nt":
                line = subprocess.list2cmdline([str(BASH), "-c", c])
                self.assertLessEqual(len(line.encode("utf-16-le")) // 2, 32_766)
            p = subprocess.run(
                [str(BASH) if os.name == "nt" else "/bin/bash", "-n", "-c", c],
                capture_output=True,
                timeout=5,
            )
            self.assertEqual(p.returncode, 0, p.stderr[:150])


if __name__ == "__main__":
    unittest.main()
