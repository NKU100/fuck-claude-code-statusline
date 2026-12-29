"""One lightweight waiter for a single, already verified interactive session."""
import _winapi as w
import os
import sys
import time

# Exit zero can also mean forced termination. Only a deliberate stop opts out.
PLANNED_EXIT = 73


def enabled(path, render_hash, hook_hash, bash):
    # No imports or disk reads in the steady-state wait.
    import hashlib
    import json

    def same(string, digest):
        return isinstance(string, str) and hashlib.sha256(string.encode()).hexdigest() == digest

    try:
        with open(path, "rb") as src:
            data = json.load(src)
        status = data["statusLine"]
        hooks = [item for group in data["hooks"]["SessionStart"] for item in group["hooks"]
                 if item.get("type") == "command" and same(item.get("command"), hook_hash)]
        return (not data.get("disableAllHooks") and len(hooks) == 1
                and data["env"]["CLAUDE_CODE_GIT_BASH_PATH"] == bash
                and status.get("type") == "command" and status.get("refreshInterval") == 1
                and same(status.get("command"), render_hash))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def supervise(root, launch, allowed, retry_ms=(0, 1000, 5000), stable_seconds=60):
    failures = 0
    while w.WaitForSingleObject(root, 0) == w.WAIT_TIMEOUT:
        try:
            worker = launch()
        except OSError:
            worker = None
        if worker is not None:
            try:
                start = time.monotonic()
                signal = w.WaitForMultipleObjects([root, worker], False, w.INFINITE)
                if signal != w.WAIT_OBJECT_0 + 1 or w.GetExitCodeProcess(worker) == PLANNED_EXIT:
                    return
                if time.monotonic() - start >= stable_seconds:
                    failures = 0
            finally:
                w.CloseHandle(worker)
        if failures >= len(retry_ms):
            return
        if w.WaitForSingleObject(root, retry_ms[failures]) != w.WAIT_TIMEOUT or not allowed():
            return
        failures += 1


def main():
    _, root_text, lock_text, command, path, render_hash, hook_hash, bash = sys.argv
    root, lock = int(root_text), int(lock_text)
    # Forward only the two inherited objects. A surviving controller keeps
    # the session claim even if this waiter unexpectedly exits.
    class Info:
        lpAttributeList = {"handle_list": [root, lock]}

    def launch():
        process, thread, _, _ = w.CreateProcess(
            sys.executable, command, None, None, True, 0x08000000, None, None, Info())
        w.CloseHandle(thread)
        return process

    def still_enabled():
        return enabled(path, render_hash, hook_hash, bash)

    try:
        os.set_handle_inheritable(root, True)
        os.set_handle_inheritable(lock, True)
        supervise(root, launch, still_enabled)
    finally:
        w.CloseHandle(lock)
        w.CloseHandle(root)


if __name__ == "__main__":
    main()
