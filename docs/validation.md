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

We measured [the Git Bash cutoff](internals.md#command-size-warnings) on Windows 11 (build 26100) with Git for Windows `2.56.1.windows.2`, MSYS2 runtime `3.6.12-1`, GNU Bash `5.3.20(1)-release` and 64-bit CPython 3.15.3. Python passed each ASCII script as a single `-c` argument to both `usr/bin/bash.exe` and the `bin/bash.exe` wrapper. This probe runs without Claude Code.

In the original length test, each script printed `${#BASH_EXECUTION_STRING}`, the number of characters Bash received. A trailing comment padded the script to the requested size. Both entry points produced the same results.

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

In a separate control we changed only the child process’s `LC_ALL`. Both entry points returned 8,186 ASCII characters under `C.UTF-8`, 8,188 under `zh_CN.GB18030`, 8,190 under `zh_CN.GBK` and 8,191 under `C` for a 12,000-character script. These match the [locale-dependent calculation](internals.md#command-size-warnings).

### Source history

The upstream [2009 source](https://github.com/git-for-windows/msys2-runtime/blob/66a83f3eac1c9c8ad575c117b7c49995dc549d26/winsup/cygwin/glob.cc#L102-L103) used 16,384 slots. Cygwin [removed that local definition](https://github.com/git-for-windows/msys2-runtime/commit/d7bcd2a16f4dfad45357c57bc6334db51652215e) in February 2012 and [set it to 8,192](https://github.com/git-for-windows/msys2-runtime/commit/1d928241e113b4e0b8ea939ad6656aa01e71c829) on March 7, 2012.

We checked the 63 runtime revisions recorded in [Git for Windows package history](https://github.com/git-for-windows/MSYS2-packages/commits/main/msys2-runtime/msys2-runtime.commit) from February 21, 2023 through December 16, 2026. All 63 used 8,192 slots, the same [loop condition](https://github.com/git-for-windows/msys2-runtime/blob/facc99ac78f7a8c106872f77841302a2a2d45a11/winsup/cygwin/glob.cc#L241-L275) and a [UTF-8 value of 6](https://github.com/git-for-windows/msys2-runtime/blob/facc99ac78f7a8c106872f77841302a2a2d45a11/newlib/libc/locale/locale.c#L625-L632). This was a source review. The measurements above cover the installed binaries on the test machine.

### Check your installation

Run the [boundary tests](../checks/test_bash_length.py) from the repository root on Windows. They also run in the full offline suite.

```console
python -I -S -B -X utf8 checks/test_bash_length.py
```

The standalone run reports results for Git’s direct Bash and its wrapper. To check a custom build, append `--bash "C:\path\to\bash.exe"`. Test the executable with the MSYS2 runtime you intend to use. The argument parser lives in `msys-2.0.dll`, so rebuilding Bash alone may leave the cutoff unchanged.

The tests use `C.UTF-8` without inherited Bash startup scripts or MSYS options. They compare the complete `-c` script with `BASH_EXECUTION_STRING` at 7,999, 8,000, 8,001, 8,185, 8,186, 8,187, 8,192 and 12,000 ASCII bytes. Both entry points on the test machine preserved 8,186 bytes and truncated the larger samples at that length. A build that preserves longer arguments passes too.

A separate test passes each command from `settings.fragment.json` as a quoted positional argument and checks every byte returned by Bash. This exercises argument parsing without executing either embedded command. If the test reports truncation, shorten the commands or verify a different runtime before installing. A successful build alone cannot confirm that Git Bash received the entire script.

### Build-time checks

Both `build.py --write` and `build.py --check` probe the **newly generated** commands on the Windows build host. On 2026-12-30, with the Git installation described above, both modes reported the following for the [current test fragment](#windows-command-line-boundary).

```text
Git Bash usr/bin/bash.exe on this build host received 8186 of 12000 ASCII probe bytes. 2/2 commands intact.
Git Bash bin/bash.exe on this build host received 8186 of 12000 ASCII probe bytes. 2/2 commands intact.
```

The first count describes a padded sample. The second counts the actual commands that matched byte for byte. Both the 7,258-byte status command and the 7,257-byte startup command survived. Local results and warnings stay out of the distributed JSON and checksums.

The [distribution tests](../checks/test_distribution.py) also exercised both modes in disposable checkouts on the same machine.

| Input | Observation | Result for both modes |
| --- | --- | --- |
| Custom renderer producing 9,669- and 9,672-byte commands | Both Bash entry points returned 8,186 bytes for each command | Warnings, exit 0 |
| Git Bash unavailable | Local argument handling marked unverified | Warning, exit 0 |
| Compressible 24,000-character addition to the watchdog | Both scripts arrived intact, but the estimated watchdog launch exceeded 32,766 units | Warning, exit 0 |
| Status command alone occupying 43,156 UTF-16 units | Exceeded the Windows limit before adding any launcher arguments | Exit 1, fragment, updater and manifest unchanged |

The [probe tests](../checks/test_launch_checks.py) cover separate read-back when the combined probe would overflow, timeouts, unexpected output and inert command arguments. The [full offline suite](#recheck-a-checkout) also exercises the actual Windows launch boundary. Run it on each target Windows machine before installing a build that produced a warning. If the target reports truncation, shorten the commands or verify a different Git installation.

## Windows command line boundary

On 2026-12-30 we tested the [`CreateProcessW` limit](internals.md#windows-command-line-limit) on Windows 11 build 26100 with 64-bit CPython 3.15.3 and Git for Windows `2.56.1.windows.2` under `C:\Program Files\Git`. Each number below counts UTF-16 code units in the **complete outer command line**, including quoting and excluding the terminating NUL.

| Executable | Last intact | First failure | Observed failure |
| --- | ---: | ---: | --- |
| Native `python.exe` | 32,766 | 32,767 | Windows error 206 before process creation |
| Direct `usr\bin\bash.exe` | 32,766 | 32,767 | Windows error 206 before process creation |
| Wrapper `bin\bash.exe` | 32,755 | 32,756 | Wrapper started, reported `error launching git` and exited with code 1 |

The [boundary tests](../checks/test_windows_length.py) pad the final argument and compare every byte returned by the child. The Python probe includes a space, a double quote, a non-BMP character and a trailing backslash. The watchdog's command builder accepted 32,765 and 32,766 units and rejected 32,767. We also sent the oversized arguments directly to Windows to verify the error independently.

At exactly 32,766 units, the packaged watchdog code also launched a test worker using a nested command line. The worker wrote the full argument to a temporary file and exited with the planned shutdown code. Adding one unit to the nested argument caused the outer launch check to reject it.

Both Bash probes keep `-c` short and put the padding in an unquoted ASCII argument so the [MSYS2 script cutoff](#git-bash-command-length) cannot hide the Windows boundary. Git for Windows [installs a compatibility wrapper](https://github.com/git-for-windows/MINGW-packages/blob/1263be20973d5739ce5bb8846dc5b0f57a772f85/mingw-w64-git/PKGBUILD#L578-L583) at `bin\bash.exe`. The wrapper [expands the executable directory](https://github.com/git-for-windows/MINGW-packages/blob/1263be20973d5739ce5bb8846dc5b0f57a772f85/mingw-w64-git/git-wrapper.c#L495-L512) in its [command template](https://github.com/git-for-windows/MINGW-packages/blob/1263be20973d5739ce5bb8846dc5b0f57a772f85/mingw-w64-git/compat-bash.rc#L3) and [starts Bash with the rewritten command line](https://github.com/git-for-windows/MINGW-packages/blob/1263be20973d5739ce5bb8846dc5b0f57a772f85/mingw-w64-git/git-wrapper.c#L876-L905).

In this installation both paths were quoted. Replacing `bin\bash.exe` with `bin\..\usr\bin\bash.exe` added 11 units, so 32,755 became 32,766 in the second launch. The difference can vary with path quoting and wrapper implementation.

Run the same probe from the repository root on Windows. It uses only short-lived Python and Git Bash children and also runs in the offline suite.

```console
python -I -S -B -X utf8 checks/test_windows_length.py -v
```

The accompanying offline checks used fragment SHA-256 `81d17722d4188e3ebeee293077a074f2476438bd7e00cee106bf9c4e819abe6f`. With the direct Bash path above, the serialized `bash.exe -c` invocations measured 7,339 units for `statusLine` and 7,312 for `SessionStart`. The [multi-window measurements](#controlled-tests-with-automatic-git-bash-discovery) used the earlier fragment identified there.

## Recheck a checkout

From the repository root, run the offline suite. It uses synthetic input, short-lived test processes and temporary settings files. The Windows-specific checks are skipped on other platforms.

```console
python -I -S -B -X utf8 checks/run_checks.py
```

The suite checks the packaged commands against the source, tests the renderer and exercises the installer and rollback. Windows checks cover process identity, cancellation scope, pipe clients, session rebinding and watchdog recovery. These checks do not reproduce the multi-window CLI run. For a new manual test, use a separate profile, a fresh CLI and the [diagnostic events](internals.md#checking-a-new-session).

To identify this specific problem, match the target PIDs of repeated `taskkill.exe` requests from one Claude process to the PIDs of its previous status commands. A slow display or a high system-wide count of helpers alone cannot establish that link. With the guard enabled, a `cancel_status` event whose `target` matches the `pid` of an earlier `render` event identifies a handled cancellation. During normal operation you can see many `served` events without a cancellation.
