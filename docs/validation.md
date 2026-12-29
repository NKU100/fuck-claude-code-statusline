# Windows validation

[English](../README.md) · [中文说明](../README.zh-CN.md) · [How it works](internals.md)

## What the measurements show

With the guard ready, all **40 observed cancellation requests** for registered status renders went through their private jobs. Another seven requests fell in startup or recovery windows and used native cleanup. These observations measure which cancellation path ran. They do not quantify CPU savings or guarantee smooth rendering.

### Test setup

The integration runs on 2026-12-29 used Windows, native Claude Code 2.1.358, Git Bash, 64-bit CPython 3.15.3 and a one-second refresh interval. The CLI ran in separate test profiles, workspaces and Windows jobs with a loopback model stub. The fragment SHA-256 was `c980f92e1937700085f1c3d96c8188956ea0ab297e34be622b8e36b7ffb2a2ba`.

Process creation and exit records were correlated with the controller’s registration, reply and cancellation events. Counts include the target CLIs, their foreground companions and prewarmed CLIs. The totals exclude shutdown cleanup, renders after rollback and a separate delay experiment. Only aggregate results are included here to keep host and process identifiers private.

| State at refresh | Bash starts | Service replies | Separate Python starts | Cancel requests | Handled by controller |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before first readiness | 21 | 0 | 21 | 4 | 0 |
| Ready | 415 | 398 | 6 | 40 | 40 |
| Overlapping a forced failure and recovery | 3 | 0 | 3 | 3 | 0 |
| **Total** | **439** | **398** | **30** | **47** | **40** |

Columns overlap. A reply can precede a cancellation. During the ready period, all 415 shells were registered and 25 of the 40 requests arrived while the target was still running. All 17 starts without a service reply received a cancellation request. Six of those starts also launched Python separately.

### Other observations

| Scenario | Result |
| --- | --- |
| Background and resume | In one background run the same controller remained active across a resume after 124.83 seconds. Across 115 consecutive launch intervals, the median was 1,000 ms and the range was 482–2,350 ms. Actual screen paint times can differ. |
| Controller crash | The original watchdog restored protection after 2,444 ms in one trial. Claude stayed alive. Six consecutive replies followed recovery, then another six after `/clear` changed the session ID. |
| Deliberately slow render | A separate instrumented command delayed one render by 2.4 seconds. The shell was cancelled after 975 ms. The next five refreshes received service replies without starting standalone Python. The delay is absent from the shipped fragment. |
| Configuration change | Changing `padding` left the guard active. Editing whitespace in the status command caused the old controller and watchdog to exit after about 720 ms in one test. The CLI continued to run. |
| Scope | A simulated SDK invocation and `/clear` on a CLI with no existing binding did not start protection. |

Results are specific to this environment and workload. The POSIX command was exercised under Git sh on Windows. Native macOS behavior remains unverified. In particular, a visible status line can still be using the standalone renderer.

## Recheck a checkout

From the repository root, run the offline suite. It uses synthetic input, short-lived test processes and temporary settings files. The Windows-specific checks are skipped on other platforms.

```console
python -I -S -B -X utf8 checks/run_checks.py
```

The suite checks the packaged commands against the source, tests the renderer and exercises the installer and rollback. Windows checks cover process identity, cancellation scope, pipe clients, session rebinding and watchdog recovery. These checks do not reproduce the historical multi-window CLI run. For a new manual test, use a separate profile, a fresh CLI and the [diagnostic events](internals.md#checking-a-new-session).
