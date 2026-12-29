# Windows validation

[English](../README.md) · [中文说明](../README.zh-CN.md) · [How it works](internals.md)

## What triggered the investigation

During a Windows slowdown with one-second refreshes, a system-wide snapshot showed 18 running `taskkill.exe` processes. We timed the original status command and a shell that did no rendering. These observations predate the guard.

| Command | Samples | Elapsed time | Calls over one second |
| --- | ---: | ---: | ---: |
| Original status command | 12 | 626–1,612 ms | 9 |
| `bash -c true` | 5 | 569–1,501 ms | 4 |

Even an empty shell could outlast the refresh interval. When another refresh arrived while an older command was still running, Claude could start a tree cancellation. Repeated cleanup across terminals could then add enough load to delay more launches. The snapshot alone cannot tell us which process caused the initial stall or how many of the 18 helpers belonged to Claude.

## Controlled tests with automatic Git Bash discovery

On 2026-12-29 the guard handled **97 of 97** status cancellations for renders that began after it became ready. Three more targeted renders that began before readiness. Claude used its native cleanup path for those requests.

The tests used Windows, native Claude Code 2.1.358, Git for Windows, 64-bit CPython 3.15.3 and a one-second refresh interval. Each launch used a new home, work directory, terminal, private daemon and Windows jobs. The model endpoint was a loopback stub. Both the launch environment and test settings omitted `CLAUDE_CODE_GIT_BASH_PATH`. The tested fragment SHA-256 was `9bb5a9804f48893bdb8ee6ea256a781525958cec5cb0fb2e4967536204183e10`.

### Slow renders

To isolate the effect of overlap, we delayed individual renders in six tests using the exact packaged commands. A test-only Bash startup file added 2.4 seconds to selected renders while the CLI kept its one-second refresh interval. Claude initiated each cancellation. The shipped commands contain no such delay.

We counted all status cancellations in the observation window, including requests from a prewarmed CLI in the same test profile.

| Scenario | Delayed renders | Handled after readiness | Native during startup |
| --- | ---: | ---: | ---: |
| Foreground | 10 | 10 / 10 | 0 |
| Cold start | 10 | 9 / 9 | 1 |
| Background and return | 20 | 28 / 28 | 0 |
| Three concurrent terminals | 48 | 50 / 50 | 2 |
| **Total** | **88** | **97 / 97** | **3** |

Of the 88 delayed renders, 86 began with protection ready and two began during startup. A further 12 cancellation requests concerned other renders in these same test profiles. Of the 97 handled requests, 61 targeted a Git wrapper and 36 targeted a directly launched Bash. Three arrived after the target had already exited. Each test observed at least five service replies after delays ended. A separate instrumented command delayed the pipe client after the handshake. It yielded another 10 handled requests, excluded above.

Each counted request had a matching helper process, target and exit timing. The process observer missed one process in a cold-start run and one in a separate baseline run. Neither gap prevented correlation of the status renders and requests reported here.

### CPU measurements and limits

Median CPU cycles per `taskkill.exe` process were 4,995,310 for the 97 handled requests and 594,258,710 for the three native startup requests. These are helper-process measurements. The startup sample is small and the cases were not matched for system load. Total CPU costs also include Claude, Bash, the controller and the watchdog. A cancellation can still take time. The longest observed helper lifetime among the handled requests was 848 ms.

### Refresh, supervision and withdrawal

- In a normal foreground run, all 21 refreshes after readiness received service replies without a separate Python renderer. Claude switched from wrapped to direct Bash in that session.
- A second session ran for 125 seconds before a forced controller exit. Over 123 consecutive steady-state launch intervals the median was 1,000 ms and the range was 820–1,182 ms. These timings measure launches, not screen paints.
- In two separate test profiles the original watchdog restored protection in 551 ms and 232 ms respectively. The second recovery happened after the time limit for a new attachment had elapsed. Both CLIs stayed alive and received six replies after recovery and six more after `/clear`.
- Restoring the private settings backup in the second session ended both workers within 568 ms. The CLI was still alive without a debugger three seconds later.

The test machine used a standard Git for Windows layout. Alternative installation roots were checked with synthetic process records. The POSIX shell branch ran under Git sh on Windows. Native macOS behavior remains unverified.

## Git Bash command length

We tested the [command size budget](internals.md#why-7800-bytes-per-command) on Windows 11 (build 26100) with Git for Windows `2.56.1.windows.2`, GNU Bash `5.3.20(1)-release` and 64-bit CPython 3.15.3. Python passed each ASCII script as a single `-c` argument to both `usr/bin/bash.exe` and the `bin/bash.exe` wrapper. This probe runs without Claude Code.

For the length test, each script printed `${#BASH_EXECUTION_STRING}`, the number of characters Bash received. A trailing comment padded the script to the requested size. Both entry points produced the same results.

| Script sent (ASCII bytes) | Length reported by Bash | Exit code |
| ---: | ---: | ---: |
| 7,800 | 7,800 | 0 |
| 8,000 | 8,000 | 0 |
| 8,185 | 8,185 | 0 |
| 8,186 | 8,186 | 0 |
| 8,187 | 8,186 | 0 |
| 8,192 | 8,186 | 0 |
| 8,300 | 8,186 | 0 |
| 12,000 | 8,186 | 0 |

**Exit code 0 alone can hide truncation.** We appended `echo end` on a new line after the comment. The 7,843-byte script printed `7843` and `end`. The 8,343-byte script printed only `8186` and still exited with code 0. When truncation removed the closing quote of an 8,316-byte assignment script, Bash reported an unexpected end of file and exited with code 2.

To check another installation, adjust `git_root` and run this Python snippet on Windows. Each row shows the entry point, bytes sent, exit code, stdout lines and stderr. Check the reported length and the final `end` marker before raising the budget.

```python
from pathlib import Path
import subprocess

git_root = Path(r"C:\Program Files\Git")
prefix = 'echo "${#BASH_EXECUTION_STRING}"\n#'
sizes = (7800, 8000, 8185, 8186, 8187, 8192, 8300, 12000)
scripts = [prefix + "x" * (size - len(prefix)) for size in sizes]
for padding in (7800, 8300):
    scripts.append(prefix + "x" * padding + "\necho end")
    scripts.append("v='" + "x" * padding + "'; echo ${#v}")

for entry in ("usr/bin/bash.exe", "bin/bash.exe"):
    for script in scripts:
        result = subprocess.run(
            [git_root / entry, "-c", script], capture_output=True, text=True
        )
        print(entry, len(script), result.returncode,
              result.stdout.splitlines(), result.stderr.strip())
```

## Recheck a checkout

From the repository root, run the offline suite. It uses synthetic input, short-lived test processes and temporary settings files. The Windows-specific checks are skipped on other platforms.

```console
python -I -S -B -X utf8 checks/run_checks.py
```

The suite checks the packaged commands against the source, tests the renderer and exercises the installer and rollback. Windows checks cover process identity, cancellation scope, pipe clients, session rebinding and watchdog recovery. These checks do not reproduce the multi-window CLI run. For a new manual test, use a separate profile, a fresh CLI and the [diagnostic events](internals.md#checking-a-new-session).

To identify this specific problem, match the target PIDs of repeated `taskkill.exe` requests from one Claude process to the PIDs of its previous status commands. A slow display or a high system-wide count of helpers alone cannot establish that link. With the guard enabled, a `cancel_status` event whose `target` matches the `pid` of an earlier `render` event identifies a handled cancellation. During normal operation you can see many `served` events without a cancellation.
