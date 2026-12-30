"""Measure the native Windows to Git Bash argument path without invoking Claude."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path[:0] = [str(HERE), str(HERE.parent / "source")]

from launch_checks import bash_env
from test_package import BASH

SHELLS = (BASH, BASH.parents[2] / "bin/bash.exe")


@unittest.skipUnless(os.name == "nt", "requires Git for Windows")
class BashLength(unittest.TestCase):
    def read_back(self, shell, script, *args):
        if not shell.is_file():
            self.skipTest(f"Missing Git Bash entry point {shell}")
        proc = subprocess.run(
            [str(shell), "-c", script, *args],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, env=bash_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[:200])
        return proc.stdout

    def test_quoted_scripts_at_the_warning_and_observed_cutoff(self):
        prefix = 'printf "%s" "$BASH_EXECUTION_STRING"\n#'
        for shell in SHELLS:
            with self.subTest(shell=shell):
                cutoff = None
                previous = 0
                for size in (7999, 8000, 8001, 8185, 8186, 8187, 8192, 12000):
                    # A truncated comment is still valid Bash and can exit successfully.
                    script = prefix.ljust(size - 4, "x") + "tail"
                    received = self.read_back(shell, script)
                    # A larger custom buffer may move the cutoff or remove it for all samples.
                    self.assertGreaterEqual(len(received), max(previous, min(size, 8186)))
                    if cutoff is None and len(received) < size:
                        cutoff = len(received)
                    self.assertEqual(received, script[:cutoff].encode("ascii"))
                    previous = len(received)
                if __name__ == "__main__":
                    result = f"truncated at {cutoff}" if cutoff else f"intact through {previous}"
                    print(f"{shell}   {result} ASCII bytes")

    def test_both_packaged_commands_survive_byte_for_byte(self):
        fragment = json.loads((HERE.parent / "settings.fragment.json").read_bytes())
        for name, item in (
            ("statusLine", fragment["statusLine"]),
            ("SessionStart", fragment["hooks"]["SessionStart"][0]["hooks"][0]),
        ):
            command = item["command"]
            for shell in SHELLS:
                with self.subTest(shell=shell, command=name):
                    # A positional argument exercises the same parser without running the hook.
                    received = self.read_back(shell, 'printf "%s" "$1"', "test", command)
                    expected = command.encode("utf-8")
                    self.assertEqual(len(received), len(expected), f"{name} truncated by {shell}")
                    self.assertEqual(received, expected)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bash", type=Path, help="test only this Git Bash executable")
    options, args = parser.parse_known_args()
    if options.bash:
        if not options.bash.is_file():
            parser.error(f"Git Bash executable not found at {options.bash}")
        SHELLS = (options.bash.resolve(),)
    unittest.main(argv=[sys.argv[0], *args])
