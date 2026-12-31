"""Render one Claude status line using Python 3 on Windows and macOS."""
import json
import os
import sys
import threading
import time


def read_payload():
    # Interrupted renders can inherit a pipe whose writer never closes it.
    alarm = threading.Timer(1.5, os._exit, args=(0,))
    alarm.daemon = True
    alarm.start()
    try:
        data = json.loads(sys.stdin.buffer.read(4 * 1024 * 1024))
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        alarm.cancel()
    return data if isinstance(data, dict) else None


def text(value):
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable())[:160].strip()


def obj(v):
    return v if isinstance(v, dict) else {}


def count(value):
    if isinstance(value, (int, float)) and 0 < value < 10**18:
        return int(value)
    return 0


def render(d, *, protected=False):
    reset, cyan, green, yellow, red, dim = ("\033[%dm" % i for i in (0, 36, 32, 33, 31, 2))
    model = text(obj(d.get("model")).get("display_name")) or "?"
    level = d.get("effort")
    if isinstance(level, dict):
        level = level.get("level")
    level = text(level).upper()
    if level:
        model += " · " + level
    cw = obj(d.get("context_window"))
    usage = obj(cw.get("current_usage"))
    cached = count(usage.get("cache_read_input_tokens"))
    used = count(usage.get("input_tokens")) + count(usage.get("cache_creation_input_tokens")) + cached
    size = count(cw.get("context_window_size"))
    # Use the full advertised context, including both kinds of cached input.
    pct = (used * 200 + size) // (size * 2) if size else count(cw.get("used_percentage"))
    pct = min(pct, 100)
    color = green if pct < 50 else yellow if pct < 80 else red
    head = f"{cyan}[{model}]{reset} {color}{used // 1000}K/{size // 1000}K({pct}%){reset}"
    stats = []
    for name, symbol in (("total_input_tokens", "↑"), ("total_output_tokens", "↓")):
        tokens = count(cw.get(name))
        if tokens:
            stats.append(f"{dim}{symbol}{tokens // 1000}K{reset}")
    if used:
        ratio = cached * 100 // used
        color = green if ratio >= 60 else yellow if ratio >= 30 else red
        stats.append(f"{color}⚡{cached // 1000}K({ratio}%){reset}")
    cost = obj(d.get("cost"))
    money = cost.get("total_cost_usd")
    if not isinstance(money, (int, float)) or not 0 <= money < 10**18:
        money = 0
    stats.append(f"{yellow}" + "$" + f"{money:.2f}{reset}")
    added, removed = (count(cost.get("total_lines_" + k)) for k in ("added", "removed"))
    diff = f"{green}+{added}{reset}{dim}/{reset}{red}-{removed}{reset}"
    seconds = count(cost.get("total_duration_ms")) // 1000
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    clock = f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s" if m else f"{s}s"
    braille = "⠋⠛⠙⠸⢰⣰⣠⣤⣄⡆⠇⠏"
    clock = (
        f"{dim}{clock}{reset} "
        f"{cyan if protected or sys.platform != 'win32' else dim}"
        f"{braille[int(time.time()) % len(braille)]}{reset}"
    )
    return f" {dim}|{reset} ".join((head, " ".join(stats), diff, clock))


if __name__ == "__main__":
    payload = read_payload()
    if payload is not None:
        try:
            sys.stdout.buffer.write((render(payload) + "\n").encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        except OSError:
            os._exit(0)
