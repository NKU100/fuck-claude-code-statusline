"""Build-time Windows launch checks. Never execute either generated command."""

import os
from pathlib import Path, PureWindowsPath
import shlex
import shutil
import subprocess
import sys

import assemble_config

WINDOWS_LIMIT = 32_766  # CreateProcessW reserves one more UTF-16 unit for the NUL.
READ_BACK = r'printf "%s\0" "$BASH_EXECUTION_STRING" "$@"'
SAMPLE = (READ_BACK + "\n#").ljust(12_000, "x")


def _available(path):
    try:
        return path.is_file()
    except OSError:
        return False


def git_bash_path():
    git = shutil.which("git.exe")
    if git:
        for root in Path(git).parents[:3]:
            shell = root / "usr/bin/bash.exe"
            if _available(shell):
                return shell
    return Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/bash.exe"


def bash_env():
    # Exclude startup scripts, imported Bash functions, MSYS options and Claude identity.
    keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env["LC_ALL"] = "C.UTF-8"
    return env


def units(text):
    return len(text.encode("utf-16-le")) // 2


def _warn(message):
    print(f"Warning: {message}", file=sys.stderr)


def _estimate(name, size):
    if size > WINDOWS_LIMIT:
        _warn(f"{name} estimated Windows command line uses {size} UTF-16 units "
              f"(limit {WINDOWS_LIMIT}). Check the target paths and quoting.")


def _watchdog_units(hook, bash):
    # Mirror controller.launch with sample handles and creation time. Only the
    # live controller knows the final paths, handles and nested command line.
    program, = shlex.split(hook.split(assemble_config.FLAGS, 1)[1])
    guard = assemble_config.module_text("watchdog.py")
    python = [sys.executable if os.name == "nt" else "python.exe", "-I", "-S", "-B", "-X", "utf8", "-c"]
    base = os.getenv("CLAUDE_CONFIG_DIR") or PureWindowsPath(os.getenv("USERPROFILE", "")) / ".claude"
    path = str(PureWindowsPath(base) / "settings.json")
    digest = "0" * 64
    root, lock = "1024", "1028"
    worker = subprocess.list2cmdline([*python, program, "watch", root, digest, "0" * 18, lock, str(bash)])
    return units(subprocess.list2cmdline([*python, guard, root, lock, worker, path, digest, digest]))


def _probe(shell, script, items):
    # Only the fixed script runs. The generated commands travel as positional data.
    result = subprocess.run(
        [str(shell), "-c", script, "probe", *(command for _, command in items)],
        stdin=subprocess.DEVNULL, capture_output=True, env=bash_env(), timeout=3,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    fields = result.stdout.split(b"\0")
    if result.returncode or len(fields) != len(items) + 2 or fields[-1]:
        raise ValueError("unexpected Bash output")
    if len(fields[0]) < len(READ_BACK) or not script.encode("ascii").startswith(fields[0]):
        raise ValueError("unexpected script prefix")
    return fields[0], fields[1:-1]


def _check_shell(shell, label, items, expansion=0):
    def size(*args):
        return units(subprocess.list2cmdline([str(shell), "-c", *args])) + expansion

    for name, command in items:
        _estimate(f"{name} via {label}", size(command))
    if not _available(shell):
        _warn(f"Git Bash {label} unavailable on this build host. Commands unverified.")
        return

    # The extra sample and second argument can overflow Windows even when each
    # real invocation fits. Fall back to separate, short read-back commands.
    if size(SAMPLE, "probe", *(cmd for _, cmd in items)) <= WINDOWS_LIMIT:
        batches = [(SAMPLE, items)]
    else:
        batches = [(SAMPLE, ())]
        for name, command in items:
            if size(READ_BACK, "probe", command) <= WINDOWS_LIMIT:
                batches.append((READ_BACK, ((name, command),)))
            else:
                _warn(f"Git Bash {label} {name} unverified. Probe would exceed the Windows limit.")

    sample = "could not verify the ASCII sample"
    intact = 0
    for script, batch in batches:
        try:
            received, values = _probe(shell, script, batch)
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            # TimeoutExpired can contain the entire command, including both payloads.
            names = ", ".join(name for name, _ in batch) or "ASCII sample"
            _warn(f"Git Bash {label} probe failed ({type(exc).__name__}). {names} unverified.")
            continue
        if script == SAMPLE:
            sample = f"received {len(received)} of {len(SAMPLE)} ASCII probe bytes"
        for (name, command), actual in zip(batch, values):
            expected = command.encode("utf-8")
            if actual == expected:
                intact += 1
                continue
            action = "truncated" if expected.startswith(actual) else "changed"
            _warn(f"Git Bash {label} on this build host {action} {name} "
                  f"({len(actual)} of {len(expected)} UTF-8 bytes received).")
    print(f"Git Bash {label} on this build host {sample}. {intact}/{len(items)} commands intact.")


def check_launches(part):
    items = assemble_config.command_items(part)
    for name, command in items:
        # The decoded script alone is a lower bound independent of the launcher's quoting.
        size = units(command)
        if size > WINDOWS_LIMIT:
            raise ValueError(f"{name} alone uses {size} UTF-16 units, exceeding the Windows "
                             f"command line limit of {WINDOWS_LIMIT}. Shorten the embedded code.")

    bash = git_bash_path() if os.name == "nt" else PureWindowsPath("bash.exe")
    _estimate("Watchdog", _watchdog_units(items[1][1], bash))
    if os.name != "nt":
        _warn("Git Bash argument handling unverified. Run the Windows checks on the target machine.")
        return
    wrapper = bash.parents[2] / "bin/bash.exe"
    inner = wrapper.parent / ".." / "usr/bin/bash.exe"
    expansion = units(f'"{inner}"') - units(subprocess.list2cmdline([str(wrapper)]))
    _check_shell(bash, "usr/bin/bash.exe", items)
    _check_shell(wrapper, "bin/bash.exe", items, expansion)
