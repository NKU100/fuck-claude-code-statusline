# fuck-claude-code-statusline

[中文说明](README.zh-CN.md) · [How it works](docs/internals.md) · [Windows test results](docs/validation.md) · [MITNC-1.0](#license)

Keep Claude Code’s **one-second status line** while reducing the CPU cost of cancelling old renders during Windows stalls. If you only want the display below, you can run [renderer.py](source/renderer.py) on its own.

```text
[My Model · HIGH] 75K/200K(38%) | ↑110K ↓3K ⚡60K(80%) $0.50 | +35/-2 | 20m25s ⠸
```

On Windows, the spinner after the elapsed time shows [how the line was rendered](docs/internals.md#checking-a-new-session). **Cyan** means the debugger registered this refresh and the controller verified the session and returned the line. A **dim** spinner means the command rendered it independently. On macOS the spinner stays cyan regardless of protection.

Try the [sample input](examples/status.json) from PowerShell. This runs the renderer once without opening Claude or reading your settings.

```powershell
Get-Content -Raw -Encoding utf8 examples/status.json | python -I -S -B -X utf8 source/renderer.py
```

The line shows model and effort, context usage, cumulative tokens in and out, the cached share of the current context, cost, line changes and elapsed time.

## How a Windows CPU spike can sustain itself

**A new refresh can trigger a cancellation if the previous `statusLine` command is still running.** We reproduced this overlap on Windows by requesting a refresh every second and delaying selected renders by 2.4 seconds.

1. Claude Code starts `taskkill /PID <pid> /T /F` to cancel the previous render and its descendants.
2. Finding and stopping those processes costs CPU time. Several terminals can incur that cost at once.
3. The extra load can slow the next Bash launch or render enough to trigger another cancellation. A brief stall can then turn into sustained CPU load.

A single slow refresh need not start this cycle. During the [original investigation](docs/validation.md#what-triggered-the-investigation), four of five `bash -c true` calls took over a second. Starting and exiting the shell alone could consume the entire refresh interval.

## Why use a debugger to handle cancellation?

We want the elapsed time to update every second, so the guard leaves Claude’s refresh schedule intact and never deliberately skips a refresh. The display can still pause. Our goal is to keep cleanup from making a stall worse.

| What you need | Where to start |
| --- | --- |
| Just the display | Run `source/renderer.py` with Python and feed it Claude’s JSON on stdin. It runs without the debugger or cancellation guard. |
| Less frequent updates are fine | Try a longer interval in your current setup. This reduces the chance of overlap. The guard in this project requires `refreshInterval` to be `1`. |
| You need one-second updates and see repeated cancellations | Use the full installation below. The resident renderer avoids repeated Python launches. The controller reduces the cost of cancelling stale renders. |

Claude decides how to cancel an old render. The rendering script has no control over that decision. `SessionStart` starts a controller and its watchdog for each eligible new CLI. **The controller attaches to that CLI as a Windows debugger** so it can observe child processes as Claude creates them. The watchdog tries to restart the controller if it crashes.

Each refresh still launches Git Bash, which normally sends the input to the controller over a local pipe. The controller assigns each verified render to a private Windows Job Object. When Claude cancels a render, it still creates `taskkill.exe`. For a matching request, the controller stops the job before the helper walks the process tree. Other requests keep their usual cleanup behavior.

The [trade-off](docs/internals.md#why-observe-the-cli) is that the resident processes and debug events cost resources even when nothing gets cancelled. In [six isolated tests](docs/validation.md#slow-renders), the guard handled **97 of 97** cancellations for renders that began after it was ready. Claude used native cleanup for three more renders that began during startup.

## Why put the code in `settings.json`?

Our machines sync only Claude Code’s user settings. A command that points to a local script would sync the path and leave the script behind. Embedding the runtime lets us move the paired `SessionStart` and `statusLine` commands together. Each machine still needs its own dependencies.

**The same cancellation design could run from external files** if you distribute them separately. This repository currently ships the full guard only in the embedded format. To keep each command short, the builder compresses the code, encodes it with Base85 and splits it across both fields. Read or edit the [source files](source/), then [rebuild](#build-from-source) and update both commands together.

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

**Apply after reviewing the path.** Open a fresh Claude session after the first installation or an upgrade from a version without live updates. The installer never adds a watchdog to an existing window. Older guards may detach when shared settings change.

```console
python -I -S -B -X utf8 update_settings.py --apply
```

The installer backs up the file, sets `statusLine.type`, `command` and `refreshInterval`, and replaces this project’s `SessionStart` entry. It preserves unrelated settings and hooks. Reapplying an identical version makes no changes. Save the printed backup path.

**Updating a running Windows session.** Once a session has started with this guard, use `--apply` from the new checkout or sync the two commands together into user settings. Running `build.py --write` alone leaves installed settings untouched. Compatible updates need no manual hook invocation or CLI restart.

The old controller keeps handling cancellations for the new command and serving the old renderer. Once the latest new invocation exits successfully and all registered renders have finished, the same watchdog replaces the controller and renderer together. Continuous cancellations can delay the switch. The spinner may briefly dim during the handoff. Changes to the watchdog, bootstrap or pipe protocol require a fresh session. See [handoff conditions](docs/internals.md#live-package-updates) and [multi-window results](docs/validation.md#live-package-updates).

Sync only code you trust. The settings contain executable code. Digests detect damage and mismatched commands but cannot identify the publisher.

**To roll back**, use the same installer version and its matching backup.

```console
python -I -S -B -X utf8 update_settings.py --restore "<absolute backup path printed by --apply>"
```

Rollback makes another backup, preserves unrelated edits and stops if the installed status line or managed hook has conflicting edits. Compatible rollbacks use the same handoff. Removing the hook ends protection. Open a fresh session when reverting to an older protocol.

## Build from source

[settings.fragment.json](settings.fragment.json) contains just the paired settings. **Never overwrite your full settings file with it.** Once merged, the runtime needs no checkout. To customize the line, edit [renderer.py](source/renderer.py), rebuild and test locally.

The builder [shortens internal Python names](docs/internals.md#name-compaction) in the controller and the combined renderer and pipe service. The source files stay readable. This saves [979 bytes across both commands](docs/validation.md#spinner-handoff) in this build. The watchdog and bootstrap keep their existing names so [compatible sessions can update in place](docs/validation.md#upgrading-to-shorter-names).

```console
python -I -S -B -X utf8 build.py --write
python -I -S -B -X utf8 build.py --check
python -I -S -B -X utf8 checks/run_checks.py
```

`--write` updates the fragment, installer digest and `SHA256SUMS.txt` inside the checkout. `--check` is read-only and compares exact bytes, which can vary with Python and zlib. For a downloaded copy, start with the offline checks. See [build and verification](docs/internals.md#build-and-verification) for details.

Both build modes [warn at 8,000 UTF-8 bytes](docs/internals.md#command-size-warnings) per command. On Windows they also pass the two new commands through local Git Bash as data. Look for `2/2 commands intact` for each Bash entry point. The separate 12,000-byte sample may be truncated even when both commands arrive intact.

Local truncation, an unavailable probe or an oversized launch estimate produces a warning. [Verify the target machine](docs/validation.md#build-time-checks) before installing, especially when syncing between machines. If a command alone exceeds the [Windows limit of 32,766 UTF-16 units](docs/internals.md#windows-command-line-limit), both modes stop before writing any files.

## License

This project uses the source-available [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). Section 2(c) allows independent users to run this status line in Claude Code for their own purposes unrelated to Anthropic. This grants no rights to Anthropic or the other parties excluded under Section 2.

The two commands in `settings.fragment.json` contain the runtime code. When sharing the repository, the fragment or the commands, include `LICENSE` to preserve the notices and restrictions required by Section 1.
