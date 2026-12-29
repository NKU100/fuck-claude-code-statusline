# Windows branch of the generated command. Only use Bash builtins on a successful request.
if [ -n "$BASH_VERSION" ] && [ -r /proc/self/winpid ]; then
    sid=$CLAUDE_CODE_SESSION_ID
    # MSYS $$ differs from the Windows PID seen by the controller.
    winpid=$(</proc/self/winpid)
    if [[ $CLAUDE_PID =~ ^[0-9]+$ && $sid =~ ^[0-9a-fA-F-]{36}$ && $winpid =~ ^[0-9]+$ ]]; then
        printf -v endpoint '\134\134.\134pipe\134ccsl-%s-%s-%s' "$CLAUDE_PID" "${sid:0:12}" "$winpid"
        if { exec 3<> "$endpoint"; } 2>/dev/null; then
            if IFS= read -r -u3 hello && [ "$hello" = "$sid" ]; then
                # A timed delimiter read on MSYS checks the pipe once per byte.
                LC_ALL=C IFS= read -r -t1 -N4194304 payload
                [ "$?" -eq 1 ] && [ -n "$payload" ] || exit 0
                if printf '%s\0' "$payload" >&3 && IFS= read -r -u3 reply; then
                    printf '%s\n' "$reply"
                fi
                exit 0
            fi
            exec 3>&-
        fi
    fi
fi
