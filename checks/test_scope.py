from pathlib import Path
import os
import sys
import unittest

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
import controller as app

BASH = str(Path(os.environ["ProgramFiles"]) / "Git/usr/bin/bash.exe")
KILL = str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe")
TOKEN = ": ccs_ab457fc1; "
SHELL = TOKEN + "IFS= read -r -t 12 d"
TEST_PID = 5412


class Policy(unittest.TestCase):
    def setUp(self):
        self.rules = app.StatusScope(BASH, SHELL, KILL)

    def test_only_the_registered_bash_line_matches(self):
        self.assertTrue(self.rules.is_render(BASH, [BASH, "-c", SHELL]))
        for case in [
            [BASH, "-c", "echo statusLine"],
            [BASH, "-c", SHELL + "; :"],
            [BASH, "-lc", SHELL],
            [BASH, "-c", SHELL, "x"],
            [BASH, "-c", SHELL.replace("ab4", "ee2")],
            [],
            ["cmd.exe", "-c", SHELL],
            [BASH, "-c", SHELL[len(TOKEN) :]],
        ]:
            with self.subTest(args=case):
                self.assertFalse(self.rules.is_render(BASH, case))
        self.assertFalse(self.rules.is_render("D:\\tmp\\bash.exe", [BASH, "-c", SHELL]))

    def test_only_one_strict_tree_cancellation_matches(self):
        pattern = [KILL, "/PID", "5412", "/T", "/F"]
        self.assertEqual(self.rules.request_pid(KILL, pattern), TEST_PID)
        for case in [
            [KILL, "/PID", "5412"],
            [KILL, "/PID", "0", "/T", "/F"],
            [KILL, "/PID", "54x2", "/T", "/F"],
            [KILL, "/PID", "5412", "/PID", "7", "/T", "/F"],
            pattern + ["/S", "host"],
            [KILL, "/IM", "bash.exe", "/T", "/F"],
            [KILL, "/PID", "-8", "/T", "/F"],
            ["fake.exe", "/PID", "5412", "/T", "/F"],
            [KILL, "/PID", "５４１２", "/T", "/F"],
            [],
            [KILL, "/PID", "052", "/T", "/F"],
        ]:
            with self.subTest(args=case):
                self.assertIsNone(self.rules.request_pid(KILL, case))
        self.assertIsNone(self.rules.request_pid("D:\\tmp\\taskkill.exe", pattern))

    def test_unknown_pid_including_non_status_cleanup_is_ignored(self):
        self.assertIsNone(self.rules.lookup(136912))
        self.assertIsNone(self.rules.lookup(106572))

    def test_refuse_a_missing_session_label(self):
        with self.assertRaises(ValueError):
            app.StatusScope(BASH, "echo a", KILL)


if __name__ == "__main__":
    unittest.main()
