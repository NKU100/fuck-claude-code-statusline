"""Check complete CreateProcessW command lines without starting Claude."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path[:0] = [str(HERE), str(HERE.parent / "source")]

from launch_checks import bash_env
from test_bash_length import SHELLS
from test_package import BASH

PYTHON = [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c"]
# A space, an escaped quote, a surrogate pair and a trailing backslash.
TAIL = ' "\U0001f331\\'


def units(line):
    return len(line.encode("utf-16-le")) // 2


def padded(args, size, tail=""):
    # Prepending ASCII leaves the quoting of the last argument unchanged.
    extra = size - units(subprocess.list2cmdline([*args, "x" + tail]))
    if extra < 0:
        raise ValueError("Probe arguments already exceed the requested size")
    return [*args, "x" * (extra + 1) + tail]


def run_probe(args, startupinfo=None):
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
        env=bash_env(), startupinfo=startupinfo, creationflags=subprocess.CREATE_NO_WINDOW,
    )


@unittest.skipUnless(os.name == "nt", "requires Windows")
class WindowsLength(unittest.TestCase):
    def test_watchdog_and_createprocess_agree_at_the_last_utf16_unit(self):
        import controller

        python = PYTHON + ["import sys;sys.stdout.buffer.write(sys.argv[1].encode())"]
        for size in (32_765, 32_766, 32_767):
            with self.subTest(size=size):
                args = padded(python, size, TAIL)
                self.assertEqual(units(subprocess.list2cmdline(args)), size)
                if size == 32_767:
                    self.assert_too_long(args)
                    with self.assertRaisesRegex(ValueError, "guard length"):
                        controller.watchdog_command(args)
                else:
                    self.assert_intact(controller.watchdog_command(args), args[-1])
                if __name__ == "__main__":
                    outcome = "WinError 206, rejected by guard" if size == 32_767 else "intact"
                    print(f"{sys.executable}   {size} {outcome}")

    def test_watchdog_rebuilds_the_worker_from_a_hook_at_the_limit(self):
        import _winapi
        import assemble_config
        import controller

        # Give the watchdog only a wait handle for this test process and a private claim.
        root = _winapi.OpenProcess(0x100000, True, os.getpid())
        self.addCleanup(_winapi.CloseHandle, root)
        lock = controller.claim(os.getpid(), time.time_ns())
        self.assertIsNotNone(lock)
        self.addCleanup(_winapi.CloseHandle, lock)
        os.set_handle_inheritable(lock, True)
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": [root, lock]}
        guard = assemble_config.module_text("watchdog.py")
        probe = "import sys,pathlib;pathlib.Path(sys.argv[4]).write_bytes(sys.argv[6].encode());sys.exit(73)"
        with tempfile.TemporaryDirectory(prefix="watchdog test ") as temp:
            marker = Path(temp) / "received.txt"
            hook = assemble_config.command(": ccs_start_01234567890123456789; ", probe, True)

            def command(payload):
                return controller.watchdog_command([
                    *PYTHON, guard, str(root), str(lock), hook, str(Path(temp) / "settings.json"),
                    "a" * 64, "b" * 64, str(marker), payload,
                ])

            payload = "x" * (32_766 - units(command(TAIL))) + TAIL
            line = command(payload)
            self.assertEqual(units(line), 32_766)
            result = run_probe(line, info)
            self.assertEqual(result.returncode, 0, result.stderr[:200])
            self.assertEqual(marker.read_bytes(), payload.encode())
            with self.assertRaisesRegex(ValueError, "guard length"):
                command("x" + payload)

    def assert_too_long(self, args):
        with self.assertRaises(OSError) as caught:
            run_probe(args)
        self.assertEqual(caught.exception.winerror, 206)

    def assert_intact(self, args, expected):
        result = run_probe(args)
        self.assertEqual(result.returncode, 0, result.stderr[:200])
        self.assertEqual(result.stdout, expected.encode())

    def test_git_bash_launches_with_an_unquoted_positional_argument(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                if not shell.is_file():
                    self.skipTest(f"Missing Git Bash entry point {shell}")
                # Keep -c short so the MSYS2 quoted-script cutoff cannot mask the OS limit.
                base = [str(shell), "-c", 'printf "%s" "$1"', "test"]
                self.assert_too_long(padded(base, 32_767))
                last = 32_766
                if shell != BASH:
                    # Git's wrapper can expand argv[0] before the second CreateProcessW.
                    inner = shell.parent / ".." / "usr" / "bin" / "bash.exe"
                    last -= units(f'"{inner}"') - units(subprocess.list2cmdline([str(shell)]))
                args = padded(base, last)
                self.assert_intact(args, args[-1])
                # A wrapper that normalizes the path may leave more room.
                while last < 32_766:
                    args = padded(base, last + 1)
                    result = run_probe(args)
                    if result.returncode:
                        self.assertEqual(result.returncode, 1, result.stderr[:200])
                        break
                    self.assertEqual(result.stdout, args[-1].encode())
                    last += 1
                if __name__ == "__main__":
                    print(f"{shell}   last intact {last}, first failure {last + 1}")


if __name__ == "__main__":
    unittest.main()
