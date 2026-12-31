"""Windows-only status line cleanup for one verified Claude CLI process."""
from __future__ import annotations

import _winapi
import hashlib
import ctypes as C
from ctypes import wintypes as W
import json
from collections import deque
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

if sys.platform != "win32" or C.sizeof(C.c_void_p) != 8:
    raise RuntimeError("Requires 64-bit Python on Windows.")

K32 = C.WinDLL("kernel32", use_last_error=True)


def _bind(name, ret, *args, dll=K32):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = ret, list(args)
    return fn


def _ok(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


class _CreateInfo(C.Structure):
    _fields_ = [("file", W.HANDLE), ("process", W.HANDLE), ("thread", W.HANDLE)]


class _Info(C.Union):
    _fields_ = [("create", _CreateInfo), ("file", W.HANDLE), ("code", W.DWORD),
                ("reserved", C.c_byte * 160)]


class _Event(C.Structure):
    _fields_ = [("type", W.DWORD), ("pid", W.DWORD), ("tid", W.DWORD), ("info", _Info)]


if C.sizeof(_Event) != 176 or _Event.info.offset != 16:
    raise RuntimeError("Unsupported debug event ABI.")

_wait = _bind("WaitForDebugEventEx", W.BOOL, C.POINTER(_Event), W.DWORD)
_continue = _bind("ContinueDebugEvent", W.BOOL, W.DWORD, W.DWORD, W.DWORD)
_preserve = _bind("DebugSetProcessKillOnExit", W.BOOL, W.BOOL)
_detach = _bind("DebugActiveProcessStop", W.BOOL, W.DWORD)
_close = _bind("CloseHandle", W.BOOL, W.HANDLE)
_EXCEPTION, _CREATE, _EXIT, _LOAD_DLL = 1, 3, 5, 6
_BREAKPOINT = 0x80000003
_HANDLED, _PASS = 0x10002, 0x80010001


def _same_file(a, b):
    return bool(a and b and os.path.isabs(a) and os.path.isabs(b)
                and os.path.normcase(a) == os.path.normcase(b))


_open = _bind("OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
_path = _bind("QueryFullProcessImageNameW", W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
_new_job = _bind("CreateJobObjectW", W.HANDLE, W.LPVOID, W.LPCWSTR)
_join_job = _bind("AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
_cancel_job = _bind("TerminateJobObject", W.BOOL, W.HANDLE, W.UINT)
_same_object = _bind("CompareObjectHandles", W.BOOL, W.HANDLE, W.HANDLE,
                     dll=C.WinDLL("kernelbase", use_last_error=True))
_query = _bind("NtQueryInformationProcess", W.LONG, W.HANDLE, W.ULONG,
               W.LPVOID, W.ULONG, C.POINTER(W.ULONG), dll=C.WinDLL("ntdll"))
_parse = _bind("CommandLineToArgvW", C.POINTER(W.LPWSTR), W.LPCWSTR, C.POINTER(C.c_int),
               dll=C.WinDLL("shell32", use_last_error=True))
_free = _bind("LocalFree", W.HANDLE, W.HANDLE)
_QUERY_LIMITED = 0x1000
_SYNCHRONIZE = 0x100000
_times = _bind("GetProcessTimes", W.BOOL, W.HANDLE, *([W.LPVOID] * 4))
_JOB_ACCESS = _QUERY_LIMITED | 0x100 | 1  # SET_QUOTA and TERMINATE for job assignment.


def _exit_age(process):
    if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
        return None
    ticks = (C.c_uint64 * 4)()
    _ok(_times(process, *(C.byref(ticks, 8 * i) for i in range(4))))
    # Use the actual Windows exit timestamp, even if polling was delayed.
    exit_ns = (ticks[1] - 116444736000000000) * 100
    return max(0.0, (time.time_ns() - exit_ns) / 1e9)


class _String(C.Structure):
    _fields_ = [("length", W.USHORT), ("capacity", W.USHORT), ("data", W.LPVOID)]


def _parent(handle):
    fields = (C.c_size_t * 6)()
    if _query(handle, 0, fields, C.sizeof(fields), None) < 0:
        return None
    return fields[5]


def _image(handle):
    name = C.create_unicode_buffer(32768)
    length = W.DWORD(len(name))
    _ok(_path(handle, 0, name, C.byref(length)))
    return name.value


def _arguments(handle):
    # ProcessCommandLineInformation is unavailable on some Windows builds.
    # Failure, truncation or an inconsistent result always leaves native cleanup intact.
    buf = C.create_string_buffer(65536 + C.sizeof(_String))
    used = W.ULONG()
    if _query(handle, 60, buf, C.sizeof(buf), C.byref(used)) < 0:
        return []
    s = _String.from_buffer(buf)
    low = C.addressof(buf)
    if (not s.data or not s.length or s.length % 2 or s.length > s.capacity
            or s.data < low + C.sizeof(s) or s.data + s.length > low + min(used.value, C.sizeof(buf))):
        return []
    text = C.wstring_at(s.data, s.length // 2)
    if "\x00" in text:
        return []
    n = C.c_int()
    values = _ok(_parse(text, C.byref(n)))
    try:
        return values[:n.value]
    finally:
        _free(values)


_member = _bind("IsProcessInJob", W.BOOL, W.HANDLE, W.HANDLE, C.POINTER(W.BOOL))


def in_job(process, job):
    result = W.BOOL()
    return bool(_member(process, job, C.byref(result)) and result.value)


def wrapper_path(bash):
    p = Path(bash)
    if p.parts[-3:] == ("usr", "bin", "bash.exe"):
        return str(p.parents[2] / "bin/bash.exe")


def matches(h, exe, cmd):
    # The Git wrapper may spell argv[0] as bin/../usr/bin/bash.exe.
    argv = _arguments(h)
    return (_same_file(_image(h), exe) and len(argv) == 3 and argv[1] == "-c"
            and os.path.isabs(argv[0]) and _same_file(os.path.normpath(argv[0]), exe)
            and (cmd(argv[2]) if callable(cmd) else argv[2] == cmd))


def identify_shell(shell, pid, command):
    error = ValueError("hook ancestry")
    native = _image(shell)
    parent = _parent(shell)
    if not matches(shell, native, command):
        raise error
    shim = wrapper_path(native)
    if not shim:
        raise error
    import shutil
    found = shutil.which("git.exe")
    root = Path(native).parents[2]
    if not any(_same_file(found, str(root / s / "git.exe"))
               for s in ("cmd", "bin", "ucrt64/bin", "mingw64/bin")):
        raise error
    if parent != pid:
        h = _ok(_open(0x1400, False, parent))
        try:
            if _parent(h) != pid or not matches(h, shim, command):
                raise error
        finally:
            _close(h)
    return native


class _Render:
    def __init__(self, process, job):
        self.process = process
        self.job = job
        self.finished = None

    def close(self):
        _close(self.process)
        _close(self.job)


class StatusScope:
    def __init__(self, bash, command, taskkill):
        if not re.match(r"^: ccs_[0-9a-f]{8,64}; ", command):
            raise ValueError("Missing status line version")
        self.bash, self.command, self.taskkill = bash, command, taskkill
        self.active = {}
        self.pending = set()
        self.retired = deque()
        self.service = None
        self.wrapper = wrapper_path(bash)
        self.wrapped = set()
        self.initial = command
        self.current = None
        self.last = None
        self.ready = False

    def approve(self, cmd):
        if cmd == self.command:
            return True
        if self.current and cmd.startswith(": ccs_") and cmd == self.current():
            self.command = cmd
            self.last = None
            self.ready = False
            return True
        return False

    def handoff(self):
        # A pending command stays covered by the old renderer through cancellation.
        if self.ready and not any(i.finished is None for i in self.active.values()):
            # If the file changed again, wait for another successful render before
            # rechecking. This runs on every debug event, including unrelated ones.
            self.ready = self.current() == self.command
            return self.ready
        return False

    def is_render(self, image, argv):
        return (_same_file(image, self.bash) and len(argv) == 3
                and _same_file(argv[0], self.bash)
                and argv[1] == "-c" and self.approve(argv[2]))

    def request_pid(self, image, argv):
        if (_same_file(image, self.taskkill) and len(argv) == 5
                and _same_file(argv[0], self.taskkill)
                and argv[1] == "/PID" and argv[3:] == ["/T", "/F"]
                and re.fullmatch("[1-9][0-9]{0,9}", argv[2])
                and int(argv[2]) < 2**32):
            return int(argv[2])
        return None

    def lookup(self, pid):
        self._expire()
        item = self.active.get(pid)
        if item is None:
            return None
        current = _open(_QUERY_LIMITED, False, pid)
        if not current:
            return None
        try:
            return item if _same_object(item.process, current) else None
        finally:
            _close(current)

    def _expire(self):
        now = time.monotonic()
        while self.retired and (len(self.retired) > 16 or self.retired[0][0] <= now):
            _, pid, item = self.retired.popleft()
            if self.active.get(pid) is item:
                del self.active[pid]
                item.close()

    def _register(self, pid, handle):
        process = _ok(_open(_JOB_ACCESS | _SYNCHRONIZE, False, pid))
        job = None
        try:
            if not _same_object(handle, process):
                raise OSError("Changed render process identity")
            # The job is private to one render. Deliberately omit kill-on-close.
            job = _ok(_new_job(None, None))
            _ok(_join_job(job, process))
            self.active[pid] = _Render(process, job)
            if self.command != self.initial:
                self.last = self.active[pid]
                self.ready = False
        except BaseException:
            if job:
                _close(job)
            _close(process)
            raise

    def created(self, root, pid, handle, emit):
        self.poll()
        self.pending.discard(pid)
        old = self.active.pop(pid, None)
        if old:
            old.close()
        self.wrapped.discard(pid)
        parent = _parent(handle)
        try:
            if parent != root:
                # Claude cancels the wrapper. Only its verified child can use the pipe.
                if parent in self.wrapped:
                    item = self.lookup(parent)
                    if (item and item.finished is None and in_job(handle, item.job)
                            and matches(handle, self.bash, self.command)):
                        self.wrapped.discard(parent)
                        emit("inner", pid=pid, target=parent)
                        if self.service:
                            try:
                                self.service(pid, emit)
                            except (OSError, RuntimeError, AttributeError):
                                emit("standalone", pid=pid)
                        return parent
                return
            image = _image(handle)
            if _same_file(image, self.wrapper) and matches(handle, self.wrapper, self.approve):
                self._register(pid, handle)
                self.wrapped.add(pid)
                emit("render", pid=pid, wrapped=True)
                return pid
            if _same_file(image, self.bash):
                args = _arguments(handle)
                if self.is_render(image, args):
                    self._register(pid, handle)
                    emit("render", pid=pid)
                    if self.service:
                        try:
                            self.service(pid, emit)
                        except (OSError, RuntimeError, AttributeError):
                            emit("standalone", pid=pid)
                    return True
                else:
                    emit("other_bash", pid=pid, argc=len(args))
                return
            if not _same_file(image, self.taskkill):
                return
            target = self.request_pid(image, _arguments(handle))
            owned = self.lookup(target) if target is not None else None
            if owned is None:
                emit("native", pid=pid, target=target)
                return
            # A cancelled render must not publish an empty successful result.
            # Acknowledge only after Windows accepts cancellation of its own job.
            helper = _ok(_open(_JOB_ACCESS, False, pid))
            try:
                if not _same_object(handle, helper):
                    raise OSError("Changed helper process identity")
                _ok(_cancel_job(owned.job, 1))
                _winapi.TerminateProcess(helper, 0)
            finally:
                _close(helper)
            emit("cancel_status", pid=pid, target=target, already_exited=owned.finished is not None)
        except OSError as error:
            emit("fallback", pid=pid, error=getattr(error, "winerror", None))

    def release(self, pid, emit):
        # Release only this registered shell. Its private job still owns the tree.
        if pid not in self.active:
            return False
        if not _detach(pid):
            emit("release_failed", pid=pid, error=C.get_last_error())
            return False
        self.pending.add(pid)
        return True

    def poll(self):
        # Detached shells have no EXIT_PROCESS_DEBUG_EVENT. Never wait for one
        # while Claude or another child is paused on a debug event.
        for pid in tuple(self.pending):
            item = self.active[pid]
            try:
                age = _exit_age(item.process)
            except OSError:
                self.pending.remove(pid)
                self.active.pop(pid).close()
                continue
            if age is not None:
                self.exited(pid, age)
        self._expire()

    def exited(self, pid, age=0.0):
        self.pending.discard(pid)
        item = self.active.get(pid)
        self.wrapped.discard(pid)
        if item and item.finished is None:
            # Retaining the object briefly lets us recognize a late cancellation
            # without ever acting on a reused PID.
            item.finished = time.monotonic() - age
            if item is self.last:
                try:
                    self.ready = _winapi.GetExitCodeProcess(item.process) == 0
                except OSError:
                    self.ready = False
            expiry = item.finished + 4
            index = len(self.retired)
            while index and self.retired[index - 1][0] > expiry:
                index -= 1
            self.retired.insert(index, (expiry, pid, item))
        self._expire()

    def close(self):
        for item in self.active.values():
            item.close()
        self.active.clear()
        self.pending.clear()
        self.retired.clear()


_attach = _bind("DebugActiveProcess", W.BOOL, W.DWORD)
_debugged = _bind("CheckRemoteDebuggerPresent", W.BOOL, W.HANDLE, C.POINTER(W.BOOL))
_proc_id = _bind("GetProcessId", W.DWORD, W.HANDLE)
_set_info = _bind("NtSetInformationProcess", W.LONG, W.HANDLE, W.ULONG,
                  C.c_void_p, W.ULONG, dll=C.WinDLL("ntdll"))
_diag = None


def emit(event, **values):
    if _diag is not None:
        try:
            _diag.write(json.dumps(dict(ms=time.time_ns() // 1000000, event=event, **values)) + "\n")
            _diag.flush()
        except OSError:
            pass


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def loaded(path, tag, command_hash):
    data = json.loads(path.read_bytes())
    line = data["statusLine"]
    if (line.get("type") != "command" or line.get("refreshInterval") != 1
            or sha(line["command"]) != command_hash or data.get("disableAllHooks")):
        raise ValueError("renderer")
    prefix = ": ccs_start_" + tag + "; "
    selected = [h["command"] for s in data["hooks"]["SessionStart"] for h in s["hooks"]
                if h.get("type") == "command" and h.get("command", "").startswith(": ccs_start_")]
    if len(selected) != 1 or not selected[0].startswith(prefix):
        raise ValueError("hook")
    return line["command"], selected[0]


def root_stamp(handle, pid):
    if not handle or _proc_id(handle) != pid or Path(_image(handle)).name.lower() != "claude.exe":
        raise ValueError("root")
    ticks = (C.c_uint64 * 4)()
    _ok(_times(handle, *(C.byref(ticks, i * 8) for i in range(4))))
    return ticks[0]


def root_identity(handle, pid):
    birth = root_stamp(handle, pid)
    present = W.BOOL()
    _ok(_debugged(handle, C.byref(present)))
    if present.value or _winapi.WaitForSingleObject(handle, 0) != 258:
        raise ValueError("busy")
    return birth


def check_root(handle, pid):
    birth = root_identity(handle, pid)
    age = time.time_ns() // 100 - (birth - 116444736000000000)
    if not 0 <= age <= 1200000000:
        raise ValueError("age")
    return birth


def check_pinned(handle, pid, birth):
    # Only a handle captured by the original SessionStart can survive past
    # the launch window. A recovery never searches for or reopens Claude.
    if root_identity(handle, pid) != birth:
        raise ValueError("instance")


# One kernel object is the ownership claim and the session binding. The watchdog
# and worker inherit the same handle, including across a replacement worker.
_SIZE = 136
_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


def claim(pid, birth, inherited=None, binding=None):
    name = f"Local\\ClaudeStatusLine-{pid}-{birth}"
    handle = _winapi.CreateFileMapping(_winapi.INVALID_HANDLE_VALUE, 0, 4, 0, _SIZE, name)
    existed = _winapi.GetLastError() == 183
    try:
        if inherited is not None:
            if not existed or not _same_object(inherited, handle):
                raise ValueError("session claim")
        elif binding:
            tag, sid = binding
            if not re.fullmatch("[0-9a-f]{64}", tag) or not re.fullmatch(_UUID, sid):
                raise ValueError("session")
            p = _winapi.MapViewOfFile(handle, 2, 0, 0, _SIZE)
            try:
                if existed and C.string_at(p, 64) != tag.encode():
                    raise ValueError("version")
                C.memmove(p, (tag + sid + sid).encode(), _SIZE)
            finally:
                _winapi.UnmapViewOfFile(p)
        if inherited is None and not existed:
            owner, handle = handle, None
            return owner
    finally:
        if handle:
            _close(handle)


@contextmanager
def session_view(handle):
    p = _winapi.MapViewOfFile(handle, 4, 0, 0, _SIZE)
    def snapshot():
        # Reject a torn write. Each request keeps one immutable ID through I/O.
        raw = C.string_at(p + 64, 72)
        sid = raw[:36].decode('ascii', 'replace')
        if raw[:36] == raw[36:] and re.fullmatch(_UUID, sid):
            return sid
    try:
        yield snapshot
    finally:
        _winapi.UnmapViewOfFile(p)


def background_job(base, job, args):
    return (job.parent == base / "jobs" and re.fullmatch("[0-9a-f]{8}", job.name)
            and len(args) > 2 and args[1] == "--bg-pty-host"
            and args[2].endswith("-pty-" + job.name))


def watchdog_command(args):
    line = subprocess.list2cmdline(args)
    # CreateProcessW allows 32,767 UTF-16 code units including the terminating NUL.
    if len(line.encode("utf-16-le")) // 2 > 32_766:
        raise ValueError("guard length")
    return line


def launch(pid, cfg, guard_code=None, path=None):
    _, start = cfg
    payload = json.load(sys.stdin.buffer)
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if (not sid or not re.fullmatch(_UUID, sid) or payload.get("session_id") != sid
            or payload.get("hook_event_name") != "SessionStart"
            or payload.get("source") not in ("startup", "resume", "fork", "clear")):
        return
    # Only the authenticated ancestry of this one hook is eligible. A PID from
    # a settings file, command line or session log is never an attach request.
    shell = _ok(_open(0x1400, False, _parent(-1)))
    try:
        resolved = identify_shell(shell, pid, start)
    finally:
        _close(shell)
    root = _ok(_open(0x101600, False, pid))
    lock = None
    try:
        birth = root_stamp(root, pid)
        if os.getenv("CLAUDE_CODE_SESSION_ATTENDED") == "0":
            host = _ok(_open(0x1400, False, _parent(root)))
            try:
                job = Path(os.environ["CLAUDE_JOB_DIR"])
                if not (_same_file(_image(root), _image(host))
                        and background_job(path.parent, job, _arguments(host))):
                    return
            finally:
                _close(host)
        # Refresh an existing claim before applying the age/debugger gates.
        # They protect new attachments, including when this hook runs much later.
        # The same watchdog owns the mapping across compatible worker upgrades.
        lock = claim(pid, birth, binding=(sha(guard_code), sid))
        if not lock:
            emit("rebound", pid=pid)
            return
        if payload["source"] == "clear":
            return
        check_root(root, pid)
        os.set_handle_inheritable(root, True)
        os.set_handle_inheritable(lock, True)
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": [root, lock]}
        python = [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c"]
        wait_args = python + [guard_code, str(root), str(lock), start, str(path),
                              sha(cfg[0]), sha(start), str(birth), resolved]
        discard = subprocess.DEVNULL
        p = subprocess.Popen(watchdog_command(wait_args),
                             stdin=discard, stdout=discard, stderr=discard, close_fds=True,
                             startupinfo=info, creationflags=0x08000200)
        emit("started", pid=pid, guard=p.pid)
    finally:
        if lock:
            _close(lock)
        _close(root)


def follow_children(handle):
    # ProcessDebugFlags is a native Windows interface. Accept it only with
    # the known initial value and a successful read back on this process.
    value = W.ULONG()
    def current():
        if _query(handle, 31, C.byref(value), 4, None) < 0:
            raise OSError("debug mode query")
        return value.value
    if current() != 0:
        raise OSError("unexpected attach mode")
    value.value = 1
    if _set_info(handle, 31, C.byref(value), 4) < 0 or current() != 1:
        raise OSError("child events unavailable")


def dispatch(pid, root=None, rule=None):
    pending = set()
    event = _Event()
    next_check = time.monotonic() + (1 if rule else 4)
    while True:
        if rule and rule.handoff():
            emit("handoff")
            raise SystemExit(74)
        if time.monotonic() >= next_check:
            if not rule:
                raise TimeoutError("guard")
            rule.current()
            next_check = time.monotonic() + 1
        if not _wait(C.byref(event), 200):
            if C.get_last_error() != 121:
                raise C.WinError(C.get_last_error())
            if rule:
                rule.poll()
            continue
        child = event.pid
        result = _HANDLED
        leave = release = False
        try:
            if event.type == _CREATE:
                if event.info.create.file:
                    _close(event.info.create.file)
                pending.add(child)
                if child == pid and rule:
                    if not _same_object(root, event.info.create.process):
                        raise OSError("changed parent")
                    follow_children(root)
                elif child != pid and rule:
                    # True releases a direct render. A wrapper stays attached until
                    # its inner shell arrives and returns the wrapper PID for release.
                    act = rule.created(pid, child, event.info.create.process, emit)
                    if act is True:
                        release = child
                    elif act != child:
                        release = act
                        leave = True
            elif event.type == _LOAD_DLL and event.info.file:
                _close(event.info.file)
            elif event.type == _EXCEPTION:
                if child in pending and event.info.code == _BREAKPOINT:
                    pending.remove(child)
                    if rule and child == pid:
                        emit("ready", pid=pid, controller=os.getpid())
                else:
                    result = _PASS
            elif event.type == _EXIT:
                pending.discard(child)
                if child == pid:
                    if rule:
                        emit("root_exit", code=event.info.code)
                    return
                if rule:
                    rule.exited(child)
        finally:
            _ok(_continue(child, event.tid, result))
        # Unrelated processes should run outside this debugger as soon as possible.
        if release and rule.release(release, emit):
            pending.discard(release)
        if leave and _detach(child):
            pending.discard(child)


def prime():
    # The debugger object is created lazily. Set detach-on-exit on this thread
    # before Claude is attached, including the very first attach event.
    hp, ht, pid, tid = _winapi.CreateProcess(
        sys.executable, subprocess.list2cmdline([sys.executable, "-I", "-S", "-B", "-c", "pass"]),
        None, None, False, 0x08000002, None, None, subprocess.STARTUPINFO())
    try:
        _ok(_preserve(False))
        dispatch(pid)
        _ok(_preserve(False))
    finally:
        _close(ht)
        _close(hp)


def watch(pid, cfg, renderer, guard_code, path):
    root = int(sys.argv[2])
    birth, lock = map(int, sys.argv[4:6])
    if sha(cfg[1]) != sys.argv[3]:
        return
    claim(pid, birth, lock)
    check_pinned(root, pid, birth)
    emit("worker", pid=pid, controller=os.getpid(), guard=os.getppid())
    code = str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe")
    rule = StatusScope(sys.argv[6], cfg[0], code)
    ns = {"__name__": "statusline"}
    exec(compile(renderer, "<statusLine>", "exec"), ns)
    # Use the already loaded watchdog's parser. Never execute a candidate
    # launcher or load a replacement renderer inside the attached worker.
    probe = {"__name__": "probe"}
    exec(guard_code, probe)
    render_hash = sha(cfg[0])
    def current():
        pair = probe["enabled"](path, render_hash, sys.argv[3], cfg[1])
        if pair is False:
            emit("rollback")
            raise SystemExit(73)
        return pair and pair[3]
    rule.current = current
    prime()
    current()
    check_pinned(root, pid, birth)
    with session_view(lock) as current_session:
        def serve(child, report):
            sid = current_session()
            if sid:
                ns["service"](child, report, sid)
        rule.service = serve
        _ok(_attach(pid))
        try:
            _ok(_preserve(False))
            dispatch(pid, root, rule)
        finally:
            if _winapi.WaitForSingleObject(root, 0) == 258:
                _detach(pid)
            rule.close()
            _close(root)
            _close(lock)
            emit("done")


def entry(tag, command_hash, guard_code=None, renderer=None):
    global _diag
    if (sys.platform != "win32" or sys.version_info < (3,10)
            or os.getenv("CLAUDE_CODE_ENTRYPOINT") != "cli"
            or (os.getenv("CLAUDE_CODE_SESSION_ATTENDED") != "1" and
                not (os.getenv("CLAUDE_CODE_SESSION_ATTENDED") == "0" and os.getenv("CLAUDE_JOB_DIR")))):
        return
    try:
        if os.getenv("CLAUDE_STATUSLINE_DIAGNOSTICS") == "1":
            _diag = tempfile.NamedTemporaryFile("w", prefix="cc-status-", suffix=".jsonl",
                                                encoding="utf-8", delete=False, buffering=1)
        pid = int(os.environ["CLAUDE_PID"])
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
        if not base.is_absolute() or pid <= 0:
            return
        path = base / "settings.json"
        cfg = loaded(path, tag, command_hash)
        if len(sys.argv) == 1:
            launch(pid, cfg, guard_code, path)
        elif len(sys.argv) == 7 and sys.argv[1] == "watch":
            watch(pid, cfg, renderer, guard_code, path)
    except Exception as exc:
        emit("error", kind=type(exc).__name__, error=getattr(exc, "winerror", None),
             reason=str(exc) if type(exc) == ValueError and len(str(exc)) < 30 else "")
        if len(sys.argv) == 7 and sys.argv[1] == "watch" and not isinstance(exc, ValueError):
            raise SystemExit(1)
    finally:
        if _diag:
            _diag.close()
