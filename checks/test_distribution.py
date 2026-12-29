"""Only temporary profiles and a disposable source copy are modified by these checks."""

from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_package import original

ROOT = Path(__file__).resolve().parents[1]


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

    def test_stale_package_can_be_rebuilt_offline_without_installing(self):
        copy = self.home / "source copy"
        copy.mkdir()
        shutil.copytree(ROOT / "source", copy / "source")
        for name in "settings.fragment.json", "update_settings.py", "build.py":
            self.assertTrue((ROOT / name).is_file(), "the checkout needs a local build entry point")
            shutil.copyfile(ROOT / name, copy / name)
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
        for name in "settings.fragment.json", "update_settings.py", "source/renderer.py":
            self.assertEqual(rows[name], hashlib.sha256((copy / name).read_bytes()).hexdigest())
        checksums.write_bytes(b"")
        self.invoke(script, "--check", success=False)
        self.assertEqual(checksums.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
