# How it works

[English](../README.md) · [中文说明](../README.zh-CN.md) · [Validation](validation.md)

## Process lifetime

The settings contain two executable shell commands. The Windows structure below shows ownership and communication. Each eligible CLI has its own pair of long-lived Python processes.

```text
claude.exe
  ├─ SessionStart → Git Bash → Python bootstrap → watchdog → controller + renderer
  │                                                        ↑
  └─ statusLine   → Git Bash ── local named pipe ────────────┘
                         └──── standalone Python if the connection is unavailable
```

The startup shell and bootstrap exit after launching the watchdog. The renderer is a function inside the controller. It needs no separate resident process. On the POSIX branch, the startup hook exits and `python3` renders from stdin.

### Why observe the CLI?

**Claude owns the cancellation decision.** A renderer can finish faster, but it cannot choose how its parent cleans up a previous invocation. [The original timing samples](validation.md#what-triggered-the-investigation) show why faster formatting alone leaves a gap. Under load, Bash could take longer than a refresh interval just to start and exit.

The controller reduces the work of rendering each line and the cost of cancelling an unfinished render. Those choices have separate trade-offs.

| Decision | Benefit | Cost or limitation |
| --- | --- | --- |
| Serve renders from the controller over a local pipe | A successful request avoids starting a Python interpreter for that refresh. | Claude still starts Git Bash. A pipe connection can fail. |
| Observe child creation on the owning CLI | The controller can identify the render when it starts, then match the cancellation request before the helper walks the tree. | The debugger receives events even for unrelated children and must release them promptly. |
| Give each render its own Windows Job Object | Windows tracks descendants as they start. Cancelling one job leaves other renders and tools alone. | Each job consumes handles. If the controller cannot verify the target, Claude uses native cleanup. |
| Start one controller and watchdog per eligible CLI through `SessionStart` | The guard survives individual refreshes. The watchdog can restart a failed controller for the same CLI. | Two Python processes stay resident per protected CLI. Startup and recovery leave short gaps in protection. |

Increasing the interval can reduce overlap. Skipping a refresh would also give the previous render more time. We want elapsed time to advance once a second, so the guard leaves the refresh schedule to Claude. Both the [controller](../source/controller.py) and the [watchdog](../source/watchdog.py) check that `refreshInterval` is `1`. Changing that setting can end protection.

### Who can start the guard?

[bootstrap.py](../source/bootstrap.py) checks the platform, CLI entry point and settings pair. [controller.py](../source/controller.py) checks the event, session ID, actual parent chain, exact Bash command, Claude executable name and process creation time. A new attachment requires a live, undebugged CLI no more than 120 seconds old. There is no scan for open windows.

On Windows the startup hook verifies the actual shell image and the exact command line. It accepts a direct launch of Git’s `usr/bin/bash.exe` or a `bin/bash.exe` wrapper from the same installation. The wrapper and inner process must both have the expected parent and command. The hook resolves `git.exe` on its own PATH, allowing `cmd`, `bin`, `mingw64/bin` and `ucrt64/bin` under that same installation root. It passes the observed shell path to the worker and its replacements. A missing or mismatched Git installation prevents attachment.

For a background CLI, the job directory, parent executable and `--bg-pty-host` arguments must agree. A prewarmed eligible CLI may therefore have its own controller. An existing binding can follow a new session ID on the same process. A `clear` event can only update an existing binding. An arbitrary SDK or editor call does not qualify just by presenting a session ID.

The controller attaches to the CLI itself and temporarily receives child debug events. It requests detachment from unrelated children after classification. This adds work even when nothing is cancelled. The implementation depends on native Windows process APIs and the CLI’s launch conventions. A competing debugger, an unsupported Windows build, local restrictions or changed command arguments can prevent protection. Use this only where debugging the CLI is permitted.

### One refresh

1. The controller recognizes a direct Bash launch or the Git wrapper using the observed installation path and exact status command. It registers the direct child of Claude as the cancellation target and assigns it a private Windows Job Object. In a wrapped launch, only the first matching inner Bash with the right parent, command and job membership can open the render pipe. A CLI can switch between the two shapes during its lifetime.
2. [request.sh](../source/request.sh) reads the native Windows PID from MSYS and opens a local named pipe for this render. [service.py](../source/service.py) checks the client PID and full session ID before returning the line from [renderer.py](../source/renderer.py). A working connection uses only Bash builtins on the client.
3. If the initial connection fails, the shell can run the same renderer locally. Once it has consumed stdin, it cannot replay a failed request. A timeout, invalid input or cancellation can leave a refresh without output.

### One cancellation

The controller recognizes a direct child running the system `taskkill.exe` with the exact arguments `/PID <decimal PID> /T /F`. It requires an existing registration and compares Windows process handles to avoid confusing a reused PID with the original process. A bounded set of recently finished renders is retained for late requests, up to 16 entries for at most four seconds after exit.

For a match, the controller terminates the render’s private job and ends the matching helper with success after Windows accepts the job cancellation. The helper process is still created. An unregistered target, another tool or a different argument list keeps native handling. No system executable is replaced. A private job has no kill-on-close flag.

### Recovery and changes

The controller sets detach-on-exit behavior before attaching to Claude. [watchdog.py](../source/watchdog.py) holds the original process handle and waits for either the CLI or controller to exit. A replacement must still point to the original process and matching settings. Unexpected controller exit permits up to three retries, immediately, after one second and after five seconds. A run of at least 60 seconds resets the failure count.

The watchdog does not detect a hung controller or restart itself. A deliberate controller exit (code 73) ends supervision. The controller rechecks its configuration roughly once a second. Replacing either command, removing the hook, disabling hooks or changing the refresh interval can end protection. There is no live debugger upgrade. Changing an environment override alone does not retire the guard. Open a new CLI after changing versions or switching Git installations.

## Checking a new session

Diagnostics are off by default. To observe a new test launch, set `CLAUDE_STATUSLINE_DIAGNOSTICS=1` in a disposable shell before starting Claude. The bootstrap and controller write separate `cc-status-*.jsonl` files in the user temporary directory. Close the disposable shell after testing. These files persist and can include timestamps and process identifiers. Keep them private.

| Event | Interpretation |
| --- | --- |
| `started` | The hook launched a watchdog. The debugger may still be starting. |
| `ready` | The controller received the initial breakpoint for its CLI. |
| `render` / `served` | A matching Bash child was registered / the resident renderer sent a reply. |
| `inner` | A verified inner Bash was paired with its registered wrapper. |
| `cancel_status` | The controller handled one matched cancellation. |
| `native` / `fallback` | A helper did not match or an operation failed. |
| `rebound` | The same process accepted an updated session binding. |
| `rollback` | The controller detected a settings change and is leaving. |

The absence of `cancel_status` during normal work is expected if no renders were cancelled. To distinguish a healthy service from standalone Python, look for `ready` followed by recurring `served` events.

## Why embed the runtime?

Our devices sync `settings.json`. They can have different installation paths and no shared checkout. A local script path would require a second way to distribute and update the script. The paired commands carry the Python and shell code themselves. Git for Windows and Python remain local prerequisites on Windows.

The two entry points solve a lifetime problem. Claude can cancel any individual `statusLine` invocation, so `SessionStart` verifies the CLI and starts supervision outside the render’s process tree. The guard stays alive when a render ends. Each `statusLine` invocation can still render independently on macOS or when the Windows pipe is unavailable.

An external-file implementation could keep the same per-render jobs and cancellation checks. It would need to load and verify the files on each machine. This build’s [bootstrap](../source/bootstrap.py) expects a matching payload inside the status command, so replacing it with a path to [renderer.py](../source/renderer.py) gives you the display alone. The installer ships the complete guard only as a pair of embedded commands.

### Command size warnings

The [assembler](../source/assemble_config.py) warns on stderr for each command that reaches **8,000 UTF-8 bytes**. It counts the command after JSON decoding, including the shell and Python wrappers. We chose 8,000 as an early warning, 186 bytes below the [largest ASCII script that arrived intact](validation.md#git-bash-command-length) on our test machine. The split still balances the two commands. A custom runtime may accept larger scripts.

Both `build.py --write` and `build.py --check` run [launch checks](../source/launch_checks.py) on the freshly generated pair before replacing or comparing files. On Windows the builder finds Git via `git.exe` on PATH, falling back to the standard installation under `ProgramFiles`. It checks `usr/bin/bash.exe` and `bin/bash.exe` separately. A missing executable or a failed probe leaves that entry point unverified. Other platforms skip the Git Bash probe with a warning.

Each entry point normally needs one launch. Only a fixed `printf` script runs. A trailing comment pads it to 12,000 ASCII bytes. The script returns `BASH_EXECUTION_STRING` and the two generated commands as NUL-separated fields. The commands travel as positional arguments and are never evaluated. The probe uses `C.UTF-8` and excludes inherited shell startup scripts, MSYS options and Claude session variables.

The sample shows how many bytes arrived for that input. A full 12,000-byte result establishes only a lower bound. The builder compares each actual command byte for byte and warns on truncation or other changes. If the combined probe would exceed the Windows launch limit, it sends the sample and the two commands separately. Each launch has a three-second timeout. A failed or oversized individual probe leaves that command unverified and allows the remaining checks to continue. See the [build results](validation.md#build-time-checks).

The tested `msys-2.0.dll` identifies its source as `d25c02bd`. The cutoff arises during argument processing, before Bash executes the script.

1. When a native Windows process starts Bash, [MSYS2 reconstructs the arguments](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/winsup/cygwin/dcrt0.cc#L912-L923). With globbing enabled, [quotes alone can send a script through `globify`](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/winsup/cygwin/dcrt0.cc#L207-L223), even without a wildcard.
2. [`glob.cc` defines `MAXPATHLEN` as 8,192](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/winsup/cygwin/glob.cc#L101-L102). Its [conversion loop](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/winsup/cygwin/glob.cc#L241-L275) sets the end pointer to index 8,191 and writes another character only while at least `MB_CUR_MAX` slots separate the pointers. The loop then terminates the string, even if input remains.
3. [`MB_CUR_MAX` follows the locale](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/newlib/libc/include/stdlib.h#L65-L67). This [UTF-8 implementation sets it to 6](https://github.com/git-for-windows/msys2-runtime/blob/d25c02bd8bbfef7da4b42eab6f0834bcb9d9343e/newlib/libc/locale/locale.c#L625-L632). The last writable index is `8191 − 6 = 8185`, giving **8,186 characters** counting from zero. The buffer counts decoded characters. The byte count matches here because the commands use ASCII.

The [split payload](#build-and-verification) keeps each command shorter. For the [build used in the Windows boundary tests](validation.md#windows-command-line-boundary), the compressed payload alone is 10,364 bytes. Encoding those same bytes produces 12,955 ASCII characters with Base85 or 13,820 with Base64. Base85 saves 865 characters across both commands. This comparison excludes the wrappers.

### Windows command line limit

Windows checks the **whole command line** before a process starts. Microsoft specifies a limit of 32,767 UTF-16 code units for the `lpCommandLine` parameter of [`CreateProcessW`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessw), including the terminating NUL. That leaves **32,766 units** for the executable name as passed, argument separators, quotes, escapes and arguments. A character outside the Basic Multilingual Plane uses two units. The [Git Bash warning](#command-size-warnings) counts UTF-8 bytes in one script and addresses a separate risk after launch.

The build has one hard length check on every platform. If a decoded command alone exceeds 32,766 UTF-16 units, the paired release cannot launch that script on Windows. Both build modes fail before any output file changes. Passing this check leaves the executable path, flags and quoting to account for.

The builder warns when a complete launch **estimate** exceeds the limit. The Windows Bash estimates use the local paths, Python's argument quoting and the [wrapper's path expansion](validation.md#windows-command-line-boundary). The watchdog estimate includes the uncompressed watchdog source, the nested controller command, sample handles and creation time, and a settings path derived from the environment. It reads no user settings. Paths and handle values can differ at runtime, so estimates never block a build.

At startup the [controller](../source/controller.py) knows the exact watchdog arguments, including the Python path, embedded code, handles, nested controller command, settings path and hashes. It uses [Python's Windows quoting rules](https://docs.python.org/3/library/subprocess.html#converting-an-argument-sequence-to-a-string-on-windows) once, checks `len(line.encode("utf-16-le")) // 2` and passes that same string to `Popen`. The encoded string excludes the terminating NUL. Above 32,766 units, the hook skips the launch and records `guard length` if diagnostics are enabled. Standalone rendering remains available.

## Build and verification

[assemble_config.py](../source/assemble_config.py) strips Python comments and leading docstrings with the AST. It removes indentation, blank lines and full-line comments from the Bash template. Keep that template free of here-documents and multiline quoted literals.

The builder compresses the renderer and pipe service first. A zlib sync flush marks the end of the standalone part. The controller and embedded watchdog follow in the same stream. A separately compressed bootstrap is appended in binary. One Base85 encoding covers the combined bytes. The builder splits on a five-character boundary so the two commands can decode their own sections independently.

| Shipped command | UTF-8 bytes after parsing JSON | Bytes to warning | Bytes to observed boundary |
| --- | ---: | ---: | ---: |
| `statusLine.command` | 7,258 | 742 | 928 |
| Managed `SessionStart` command | 7,257 | 743 | 929 |

The status command holds enough data for a standalone render. The startup command holds the remainder and the SHA-256 of the finished status command. It loads the matching prefix from the same user settings, checks the compressed body, and then runs the controller. Even a whitespace edit in the status command can break the pairing. The digests detect mismatches and corruption. They cannot authenticate someone who can replace both code and digests.

- [checks/run_checks.py](../checks/run_checks.py) verifies the exact list of source, builder, installer and fragment checksums. [test_stream.py](../checks/test_stream.py) decodes both parts independently and compares the embedded Python syntax trees with the readable source. Other tests run synthetic shells and temporary processes. The suite does not start Claude.
- [build.py](../build.py) defaults to `--check`. It reconstructs the files without writing them. Exact bytes depend on AST formatting and compression. The checked-in fragment was built with 64-bit CPython 3.15.3 and zlib `1.3.1.zlib-ng` on Windows.
- `build.py --write` regenerates the paired fragment, the digest in [update_settings.py](../update_settings.py) and [SHA256SUMS.txt](../SHA256SUMS.txt). Run the offline checks again and review the changes before installing. Neither build mode reads or installs a user profile.
