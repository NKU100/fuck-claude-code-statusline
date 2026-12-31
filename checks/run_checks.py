"""Verify the distribution offline using synthetic sessions and temporary profiles."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT / "source"), str(ROOT)]

import build
import update_settings

PORTABLE = (
    "test_distribution", "test_launch_checks", "test_stream", "test_compact_names",
    "test_package", "test_update",
)
WINDOWS = (
    "test_auto",
    "test_bash_length",
    "test_guard",
    "test_hot_reload",
    "test_scope",
    "test_identity",
    "test_release",
    "test_pipe",
    "test_session",
    "test_switch",
    "test_windows_length",
)


def main():
    build.verify_distribution()
    fragment = update_settings.load_fragment(ROOT / build.FRAGMENT, update_settings.FRAGMENT_SHA256)
    import assemble_config

    assemble_config.warn_command_sizes(fragment)
    print("Verified the distribution and installer checksums.", flush=True)
    names = PORTABLE
    if os.name == "nt":
        names += WINDOWS
    else:
        print("Skipping the Windows-only tests.", flush=True)

    # Even when launched from a Claude shell, child commands must not inherit its identity.
    with tempfile.TemporaryDirectory() as profile:
        for key in (
            "CLAUDE_JOB_DIR",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_PID",
            "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_CODE_SESSION_ATTENDED",
            "CLAUDE_STATUSLINE_DIAGNOSTICS",
        ):
            os.environ.pop(key, None)
        os.environ["CLAUDE_CONFIG_DIR"] = str(Path(profile).resolve())
        suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        return 0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(str(error))
