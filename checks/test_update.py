import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

import assemble_config as mod
from test_package import original


class Update(unittest.TestCase):
    def setUp(self):
        import update_settings as u

        self.u = u
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "settings.json"
        self.contents = (json.dumps(original(), ensure_ascii=False, indent=2) + "\n").encode()
        self.target.write_bytes(self.contents)
        self.part = mod.fragment()

    def test_without_env_installs_and_restores_without_adding_any_path(self):
        self.target.write_bytes(b'{}')
        backup = self.u.apply(self.target, self.part)
        self.assertEqual(json.loads(self.target.read_bytes()), self.part)
        self.assertFalse(self.u.preview(self.target, self.part))
        self.u.restore(self.target, self.part, backup)
        self.assertEqual(self.target.read_bytes(), b'{}')

    def test_foreign_path_setting_is_preserved_without_being_required(self):
        previous = {"env": {"CLAUDE_CODE_GIT_BASH_PATH": "Z:/AnotherPC/usr/bin/bash.exe"}}
        result = self.u.merge(previous, self.part)
        self.assertEqual(result["env"], previous["env"])

    @unittest.skipUnless(os.name == "nt", "Windows settings validation")
    def test_malformed_env_is_rejected_before_write(self):
        raw = b'{"env":[]}'
        self.target.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.u.apply(self.target, self.part)
        self.assertEqual(self.target.read_bytes(), raw)
        self.assertEqual([self.target], list(self.target.parent.iterdir()))

    def test_preview_is_read_only(self):
        self.assertTrue(self.u.preview(self.target, self.part))
        self.assertEqual([self.target], list(self.target.parent.iterdir()))
        self.assertEqual(self.target.read_bytes(), self.contents)

    def test_backup_byte_exact_repeat_and_restore(self):
        a = self.u.apply(self.target, self.part)
        self.assertEqual(a.read_bytes(), self.contents)
        after = self.target.read_bytes()
        self.assertEqual(json.loads(after), mod.make(original()))
        self.assertIsNone(self.u.apply(self.target, self.part))
        self.assertEqual(len(list(self.target.parent.iterdir())), 2)
        reverse = self.u.restore(self.target, self.part, a)
        self.assertEqual(reverse.read_bytes(), after)
        self.assertEqual(self.target.read_bytes(), self.contents)

    def test_bom_crlf_kept_and_rollback_preserves_unrelated_updates(self):
        self.target.write_bytes(b"\xef\xbb\xbf" + self.contents.replace(b"\n", b"\r\n"))
        backup = self.u.apply(self.target, self.part)
        self.assertTrue(self.target.read_bytes().startswith(b"\xef\xbb\xbf{\r\n"))
        data = json.loads(self.target.read_bytes())
        data["env"]["EXTRA"] = "keep me"
        data["hooks"]["SessionStart"].insert(
            0, {"hooks": [{"type": "command", "command": "echo another"}]}
        )
        self.target.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.u.restore(self.target, self.part, backup)
        expected = original()
        expected["env"]["EXTRA"] = "keep me"
        expected["hooks"]["SessionStart"].insert(0, data["hooks"]["SessionStart"][0])
        self.assertEqual(json.loads(self.target.read_bytes()), expected)

    def test_changed_managed_renderer_never_overwritten_on_restore(self):
        backup = self.u.apply(self.target, self.part)
        data = json.loads(self.target.read_bytes())
        data["statusLine"]["command"] = "printf other"
        changed = json.dumps(data).encode()
        self.target.write_bytes(changed)
        with self.assertRaises(ValueError):
            self.u.restore(self.target, self.part, backup)
        self.assertEqual(self.target.read_bytes(), changed)

    def test_malformed_input_and_duplicate_keys_never_touched(self):
        for raw in (
            b"{}{}",
            b'{"foo":1,"foo":2}',
            b'{"hooks":[]}',
            b'{"disableAllHooks":true}',
            b"[]",
            b'{"a":NaN}',
        ):
            self.target.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.u.apply(self.target, self.part)
            self.assertEqual(self.target.read_bytes(), raw)
        self.assertEqual([self.target], list(self.target.parent.iterdir()))

    def test_detect_changes_before_replacement(self):
        self.target.write_bytes(b'{"other":1}')
        with self.assertRaises(ValueError):
            self.u.swap(self.target, self.contents, b"{}")
        self.assertEqual(self.target.read_bytes(), b'{"other":1}')

    def test_unsigned_fragment_rejected(self):
        f = self.target.with_name("settings.fragment.json")
        data = json.dumps(self.part).encode()
        f.write_bytes(data)
        self.assertEqual(self.u.load_fragment(f, hashlib.sha256(data).hexdigest()), self.part)
        f.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.u.load_fragment(f, hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    unittest.main()
