"""One lightweight waiter for a single, already verified interactive session."""
import _winapi as w
import os
import subprocess
import sys
import time

# Exit zero can also mean forced termination. Only a deliberate stop opts out.
PLANNED_EXIT = 73
HANDOFF = 74


def launcher(hook):
    # The generated entry is one single-quoted argument. Base85 has no apostrophe.
    shell, code = hook.split(" -X utf8 -c '")
    if not code.endswith("'"):
        raise ValueError
    return shell.split("; ", 1)[1], code[:-1]


def enabled(path, render_hash, hook_hash, previous=None):
    # Without the pinned hook only the original hash pair is eligible.
    # False means explicit withdrawal. An incomplete or incompatible update
    # returns None so the old worker can keep serving its registered commands.
    import base64
    import hashlib
    import json
    import re

    def parse(hook):
        shell, code = launcher(hook)
        start, blob, offset, expected, middle, digest, end = code.split('"', 6)
        cut = int(re.fullmatch(r'\);cut=([1-9][0-9]*);expected=', offset)[1])
        raw = base64.b85decode(blob)
        # Compare the shell, every fixed part of the Python entry (including
        # the ABI) and the loader bytes before considering a replacement.
        return (shell, start, middle, end, raw[cut:]), expected, digest, raw[:cut]

    try:
        with open(path, "rb") as src:
            data = json.load(src)
        status = data.get("statusLine", {})
        if (data.get("disableAllHooks") or status.get("type") != "command"
                or status.get("refreshInterval") != 1):
            return False
        line = status["command"]
        tag = re.match(r": ccs_([0-9a-f]{20}); ", line)
        hooks = [h["command"] for group in data.get("hooks", {}).get("SessionStart", [])
                 for h in group["hooks"] if h.get("type") == "command"
                 and h.get("command", "").startswith(": ccs_start_")]
        if not tag or not hooks:
            return False
        hook, = hooks
        line_hash = hashlib.sha256(line.encode()).hexdigest()
        start_hash = hashlib.sha256(hook.encode()).hexdigest()
        same = line_hash == render_hash and start_hash == hook_hash
        if previous is None:
            return same
        pair = hook, line_hash, start_hash, line
        if same:
            return pair
        if start_hash != hook_hash and hook.startswith(": ccs_start_" + tag[1] + "; "):
            shape, expected, digest, tail = parse(hook)
            if expected == line_hash and parse(previous)[0] == shape:
                head = base64.b85decode(line.split('ccsl_payload="', 1)[1].split('"', 1)[0])
                if hashlib.sha256(head + tail).hexdigest() == digest:
                    return pair
    except (OSError, LookupError, TypeError, ValueError, AttributeError, RecursionError):
        if previous is None:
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
                if signal != w.WAIT_OBJECT_0 + 1:
                    return
                code = w.GetExitCodeProcess(worker)
                if code == PLANNED_EXIT:
                    return
                if time.monotonic() - start >= stable_seconds:
                    failures = 0
                if code == HANDOFF:
                    if not allowed():
                        return
                    continue
            finally:
                w.CloseHandle(worker)
        if failures >= len(retry_ms):
            return
        if w.WaitForSingleObject(root, retry_ms[failures]) != w.WAIT_TIMEOUT or not allowed():
            return
        failures += 1


def main():
    _, root_text, lock_text, hook, path, render_hash, hook_hash, birth, bash = sys.argv
    root, lock = int(root_text), int(lock_text)
    # Forward only the two inherited objects. A surviving controller keeps
    # the session claim even if this waiter unexpectedly exits.
    class Info:
        lpAttributeList = {"handle_list": [root, lock]}

    def launch():
        command = subprocess.list2cmdline([
            sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", launcher(hook)[1],
            "watch", root_text, hook_hash, birth, lock_text, bash])
        if len(command.encode("utf-16-le")) // 2 > 32_766:
            raise OSError("worker length")
        process, thread, _, _ = w.CreateProcess(
            sys.executable, command, None, None, True, 0x08000000, None, None, Info())
        w.CloseHandle(thread)
        return process

    def still_enabled():
        nonlocal hook, render_hash, hook_hash
        updated = enabled(path, render_hash, hook_hash, hook)
        if updated:
            hook, render_hash, hook_hash = updated[:3]
        return updated

    try:
        os.set_handle_inheritable(root, True)
        os.set_handle_inheritable(lock, True)
        supervise(root, launch, still_enabled)
    finally:
        w.CloseHandle(lock)
        w.CloseHandle(root)


if __name__ == "__main__":
    main()
