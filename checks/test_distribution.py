"""Only temporary profiles and a disposable source copy are modified by these checks."""

from pathlib import Path
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_package import BASH, original

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ("settings.fragment.json", "update_settings.py", "SHA256SUMS.txt")


class Distribution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.personal = self.home / ".claude" / "settings.json"
        self.custom = self.home / "custom profile" / "settings.json"
        self.data = (json.dumps(original(), indent=2) + "\n").encode()
        for file in self.personal, self.custom:
            file.parent.mkdir()
            file.write_bytes(self.data)
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            CLAUDE_CONFIG_DIR=str(self.custom.parent),
        )

    def invoke(self, script, *args, success=True):
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(script), *map(str, args)],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            timeout=15,
        )
        if success:
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace")[:300])
        else:
            self.assertNotEqual(proc.returncode, 0)
        return proc

    def test_profile_selection_and_restore_leave_default_profile_untouched(self):
        script = ROOT / "update_settings.py"
        self.invoke(script)
        self.assertEqual(self.custom.read_bytes(), self.data)
        self.invoke(script, "--apply")
        self.assertEqual(self.personal.read_bytes(), self.data, "default profile was changed")
        cfg = json.loads(self.custom.read_bytes())
        package = json.loads((ROOT / "settings.fragment.json").read_bytes())
        self.assertEqual(cfg["statusLine"]["command"], package["statusLine"]["command"])
        self.assertEqual(cfg["hooks"]["SessionStart"][-1], package["hooks"]["SessionStart"][0])
        self.invoke(script, "--apply")
        (backup,) = self.custom.parent.glob("settings.json.bak-*")
        self.assertEqual(backup.read_bytes(), self.data)
        self.invoke(script, "--restore", backup)
        self.assertEqual(self.custom.read_bytes(), self.data)
        self.assertEqual(list(self.personal.parent.iterdir()), [self.personal])

    def test_without_an_override_preview_names_the_default_profile(self):
        self.env.pop("CLAUDE_CONFIG_DIR")
        script = ROOT / "update_settings.py"
        preview = self.invoke(script)
        self.assertIn(str(self.personal).encode(), preview.stdout)
        self.assertEqual(list(self.personal.parent.iterdir()), [self.personal])
        self.assertEqual(self.personal.read_bytes(), self.data)
        self.assertEqual(self.custom.read_bytes(), self.data)

    def test_relative_profile_is_refused_unless_file_is_explicit(self):
        self.env["CLAUDE_CONFIG_DIR"] = "custom profile"
        script = ROOT / "update_settings.py"
        self.invoke(script, "--apply", success=False)
        self.assertEqual(self.custom.read_bytes(), self.data)
        self.assertEqual(self.personal.read_bytes(), self.data)
        self.invoke(script, "--file", self.custom, "--apply")
        self.assertEqual(self.personal.read_bytes(), self.data)
        self.assertNotEqual(self.custom.read_bytes(), self.data)

    def copy_checkout(self):
        copy = self.home / "source copy"
        copy.mkdir()
        shutil.copytree(ROOT / "source", copy / "source")
        for name in (*OUTPUTS, "build.py"):
            self.assertTrue((ROOT / name).is_file(), "the checkout needs a local build entry point")
            shutil.copyfile(ROOT / name, copy / name)
        return copy

    def test_large_custom_build_warns_per_command_and_keeps_json_clean(self):
        copy = self.copy_checkout()
        renderer = copy / "source/renderer.py"
        fixture = random.Random(128).randbytes(3000).hex()
        with renderer.open("a", encoding="utf-8", newline="\n") as out:
            out.write(f"\nEXTRA_DATA = {fixture!r}\n")

        written = self.invoke(copy / "build.py", "--write")
        checked = self.invoke(copy / "build.py", "--check")
        emitted = self.invoke(copy / "source/assemble_config.py")
        part = json.loads(emitted.stdout)
        self.assertEqual(emitted.stdout, (copy / "settings.fragment.json").read_bytes())
        for proc in (written, checked, emitted):
            lines = [line for line in proc.stderr.decode("utf-8").splitlines() if "threshold" in line]
            self.assertEqual(len(lines), 2, lines)
            for label, item in (
                ("statusLine", part["statusLine"]),
                ("SessionStart", part["hooks"]["SessionStart"][0]["hooks"][0]),
            ):
                size = len(item["command"].encode("utf-8"))
                self.assertGreater(size, 8186)
                self.assertTrue(any(label in line and str(size) in line for line in lines), lines)
        if os.name == "nt" and BASH.is_file():
            for proc in (written, checked):
                self.assertIn(b"usr/bin/bash.exe", proc.stdout)
                self.assertIn(b"12000", proc.stdout)
                if (BASH.parents[2] / "bin/bash.exe").is_file():
                    self.assertIn(b"Git Bash bin/bash.exe ", proc.stdout)
                # A custom runtime that receives the full sample may also preserve these commands.
                if b"8186 of 12000" in proc.stdout:
                    for label in (b"statusLine.command", b"SessionStart"):
                        self.assertTrue(any(label in line and b"truncated" in line
                                            for line in proc.stderr.splitlines()), proc.stderr[:500])

    def test_impossible_windows_field_stops_both_modes_before_any_write(self):
        copy = self.copy_checkout()
        files = [copy / name for name in OUTPUTS]
        before = [path.read_bytes() for path in files]
        data = random.Random(47).randbytes(26_000).hex()
        with (copy / "source/renderer.py").open("a", encoding="utf-8", newline="\n") as out:
            out.write(f"\nEXTRA_DATA = {data!r}\n")
        for mode in ("--check", "--write"):
            with self.subTest(mode=mode):
                proc = self.invoke(copy / "build.py", mode, success=False)
                self.assertIn(b"32766", proc.stderr)
                self.assertIn(b"statusLine.command", proc.stderr)
                self.assertNotIn(data[:64].encode(), proc.stderr)
                self.assertEqual([path.read_bytes() for path in files], before)

    def test_missing_git_bash_reports_unverified_without_changing_the_build(self):
        copy = self.copy_checkout()
        self.invoke(copy / "build.py", "--write")
        paths = [copy / name for name in OUTPUTS]
        before = [path.read_bytes() for path in paths]
        self.env["PATH"] = str(self.home)
        # Windows can restore ProgramFiles during process creation. Override it after startup.
        launcher = self.home / "without_git.py"
        launcher.write_text(
            'import os, runpy, sys\nos.environ["ProgramFiles"] = os.getcwd()\n'
            'runpy.run_path(sys.argv.pop(1), run_name="__main__")\n', encoding="utf-8",
        )
        for mode in ("--check", "--write"):
            with self.subTest(mode=mode):
                proc = self.invoke(launcher, copy / "build.py", mode)
                self.assertIn(b"Git Bash", proc.stderr)
                self.assertIn(b"unverified", proc.stderr)
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_watchdog_launch_estimate_is_advisory_in_both_modes(self):
        copy = self.copy_checkout()
        # Repetition compresses well in the hook but expands in the watchdog's -c argument.
        with (copy / "source/watchdog.py").open("a", encoding="utf-8", newline="\n") as out:
            out.write("\nFIXTURE = '" + "x" * 24_000 + "'\n")
        for mode in ("--write", "--check"):
            with self.subTest(mode=mode):
                proc = self.invoke(copy / "build.py", mode)
                self.assertIn(b"Watchdog", proc.stderr)
                self.assertIn(b"32766", proc.stderr)
                self.assertNotIn(b"threshold", proc.stderr)

    def test_stale_package_can_be_rebuilt_offline_without_installing(self):
        copy = self.copy_checkout()
        script = copy / "build.py"
        fragment = copy / "settings.fragment.json"
        before = fragment.read_bytes()
        renderer = copy / "source/renderer.py"
        renderer.write_bytes(renderer.read_bytes() + b"\nBUILD_FIXTURE = True\n")
        self.invoke(script, "--check", success=False)
        self.assertEqual(fragment.read_bytes(), before)
        self.invoke(script, "--write")
        self.assertNotEqual(fragment.read_bytes(), before)
        self.invoke(script, "--check")
        self.invoke(copy / "update_settings.py", "--file", self.custom)
        self.assertEqual(self.personal.read_bytes(), self.data)
        self.assertEqual(self.custom.read_bytes(), self.data)
        checksums = copy / "SHA256SUMS.txt"
        self.assertTrue(checksums.is_file())
        rows = dict(
            reversed(line.split("  ", 1)) for line in checksums.read_text("utf-8").splitlines()
        )
        for name in ("settings.fragment.json", "update_settings.py", "source/renderer.py",
                     "source/launch_checks.py", "source/compact_names.py"):
            self.assertEqual(rows[name], hashlib.sha256((copy / name).read_bytes()).hexdigest())
        checksums.write_bytes(b"")
        self.invoke(script, "--check", success=False)
        self.assertEqual(checksums.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
