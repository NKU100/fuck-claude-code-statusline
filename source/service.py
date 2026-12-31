"""The Windows controller loads these functions once from the verified status command."""
def service(pid, emit, sid=None):
    import ctypes as c
    import _winapi as w
    client = c.windll.kernel32.GetNamedPipeClientProcessId
    if sid is None:
        sid = os.environ["CLAUDE_CODE_SESSION_ID"]
    slash = chr(92)
    # A cancelled render can still hold both pipe instances as the next Bash starts.
    name = slash.join(("", "", ".", "pipe", "ccsl-" + os.environ["CLAUDE_PID"] + "-" + sid[:12] + "-" + str(pid)))

    def await_io(op):
        if w.WaitForSingleObject(op.event, 850):
            op.cancel()
            op.GetOverlappedResult(True)
            raise TimeoutError()
        if op.GetOverlappedResult(True)[1]:
            raise OSError()
        return op

    def talk(h, pending):
        def send(value):
            data = (value + "\n").encode("utf-8")
            await_io(w.WriteFile(h, data, True)[0])
        try:
            await_io(pending)
            who = c.c_ulong()
            if not client(c.c_void_p(h), c.byref(who)) or who.value != pid:
                return
            send(sid)
            data = bytearray()
            while len(data) < 4194304:
                part = await_io(w.ReadFile(h, 16384, True)[0]).getbuffer()
                if not part:
                    return
                data.extend(part)
                if data.endswith(b"\0"):
                    d = json.loads(data[:-1])
                    if isinstance(d, dict) and d.get("session_id") == sid:
                        send(render(d, protected=True))
                        emit("served", pid=pid)
                    return
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            w.CloseHandle(h)

    # Git Bash does a short metadata open before its actual duplex open.
    for index in range(2):
        flags = w.PIPE_ACCESS_DUPLEX | w.FILE_FLAG_OVERLAPPED
        if index == 0:
            flags |= w.FILE_FLAG_FIRST_PIPE_INSTANCE
        try:
            # PIPE_REJECT_REMOTE_CLIENTS. Each connection must also match this render PID.
            h = w.CreateNamedPipe(name, flags, 8, 2, 16384, 16384, 50, 0)
        except OSError:
            return
        try:
            op = w.ConnectNamedPipe(h, overlapped=True)
            threading.Thread(target=talk, args=(h,op),daemon=True).start()
        except (OSError, RuntimeError):
            w.CloseHandle(h)
            return
