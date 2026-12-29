# fuck-claude-code-statusline

[中文说明](README.zh-CN.md) · [How it works](docs/internals.md) · [Windows test results](docs/validation.md)

Keep Claude Code’s **one-second status line** and reduce the CPU cost of cancelling stale renders during Windows stalls. The renderer and its Windows cancellation guard travel together in your user `settings.json`.

```text
[My Model · HIGH] 75K/200K(38%) | ↑110K ↓3K ⚡60K(80%) $0.50 | +35/-2 | 20m25s ⠸
```

Try the [sample input](examples/status.json) from PowerShell. This runs the renderer once without opening Claude or reading your settings.

```powershell
Get-Content -Raw -Encoding utf8 examples/status.json | python -I -S -B -X utf8 source/renderer.py
```

The line shows model and effort, context usage, cumulative tokens in and out, the cached share of the current context, cost, line changes and elapsed time.

## Why two commands?

During a stall, a new refresh can arrive before the previous one finishes. On Windows we saw Claude Code repeatedly launch `taskkill /T /F` to cancel those renders. Across several terminals, that cleanup can add CPU load right when the machine is struggling.

1. `SessionStart` starts a watchdog and controller for each eligible new CLI process. **The controller attaches to that CLI as a Windows debugger.** It observes child creation and hosts the renderer.
2. `statusLine` still runs once per refresh. Git Bash normally uses builtins to send JSON to the renderer over a local named pipe. If the connection is unavailable, it can run Python directly.
3. When Claude cancels a registered render, the controller can stop its private Windows Job Object and complete the matching `taskkill.exe` request before the helper walks the process tree. Other commands keep their usual cleanup behavior.

Claude still creates the helper. Debug events have a cost, and rendering can still stall. The guard adds no refresh throttling or deliberate frame skipping. In [six isolated Windows tests](docs/validation.md), it handled **97 of 97** cancellations while ready. Three more during startup used native cleanup.

## Requirements

| Platform | Runtime |
| --- | --- |
| Windows | Native `claude.exe`, Git for Windows, 64-bit CPython 3.10+ available as `python` or `py -3` from Git Bash. Tested with Claude Code 2.1.358. |
| macOS | The same renderer runs through `python3` on every refresh. The Windows hook exits immediately. The POSIX path was tested under Git sh on Windows. A Mac has yet to be tested. |

Only the Python standard library is required. Review the [source](source/) and [debugger boundaries](docs/internals.md) before installing. Another debugger, local policy or a change in Claude’s process model can prevent attachment. Standalone rendering can still show a working line. Check for `ready` followed by `served` in the optional [diagnostic logs](docs/internals.md#checking-a-new-session).

On Windows you can omit `env.CLAUDE_CODE_GIT_BASH_PATH`. The guard verifies the Bash process that actually ran the hook, its parent chain and the full command. It accepts direct launches and the Git for Windows wrapper. The hook must find a matching installation of Git through its own PATH. Unrecognized layouts keep native cancellation.

Sync both commands together and install the dependencies on each device. The installer preserves existing environment settings. If you previously pinned Bash, Claude itself may still use that path, so review any machine-specific override before syncing. Keep full settings and backups private as they can contain credentials.

## Install

Run these commands from the checkout or extracted archive. On macOS substitute `python3` for `python`.

**Check the package and preview the target.** The tests use synthetic processes and temporary profiles. The preview prints the path without writing it.

```console
python -I -S -B -X utf8 checks/run_checks.py
python -I -S -B -X utf8 update_settings.py
```

By default the installer reads `~/.claude/settings.json`. An absolute `CLAUDE_CONFIG_DIR` selects a different directory. An explicit `--file "<path to settings.json>"` takes precedence. Use the same target for preview, installation and rollback. The file must already exist as a regular, unlinked UTF-8 JSON file. On Windows use the full long path. The installer rejects short 8.3 aliases.

**Apply after reviewing the path.** Finish sessions that rely on an older guard first. Changing shared settings can cause the old guard to detach. Start a fresh Claude session after applying.

```console
python -I -S -B -X utf8 update_settings.py --apply
```

The installer backs up the file, sets `statusLine.type`, `command` and `refreshInterval`, and replaces this project’s `SessionStart` entry. It preserves unrelated settings and hooks. Reapplying an identical version makes no changes. Save the printed backup path.

**To roll back**, use the same installer version and its matching backup.

```console
python -I -S -B -X utf8 update_settings.py --restore "<absolute backup path printed by --apply>"
```

Rollback makes another backup, preserves unrelated edits and stops if the installed status line or managed hook has conflicting edits. Open a fresh session afterwards.

## Build from source

[settings.fragment.json](settings.fragment.json) contains just the paired settings. **Never overwrite your full settings file with it.** Once merged, the runtime needs no checkout. To customize the line, edit [renderer.py](source/renderer.py), rebuild and test locally.

```console
python -I -S -B -X utf8 build.py --write
python -I -S -B -X utf8 build.py --check
python -I -S -B -X utf8 checks/run_checks.py
```

`--write` updates the fragment, installer digest and `SHA256SUMS.txt` inside the checkout. `--check` is read-only and compares exact bytes, which can vary with Python and zlib. For a downloaded copy, start with the offline checks. See [build and verification](docs/internals.md#build-and-verification) for details.
