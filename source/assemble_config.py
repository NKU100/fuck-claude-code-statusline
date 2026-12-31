"""Build self-contained statusLine and SessionStart commands without reading user settings."""
import ast
import base64
import copy
import hashlib
import json
from pathlib import Path
import re
import shlex
import sys
import zlib

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))  # Direct execution with python -I.

if __package__:
    from .compact_names import shorten
else:
    from compact_names import shorten

WARN_BYTES = 8_000
MARK = re.compile(r"^: ccs_start_[0-9a-f]{20}; ")
FLAGS = ' -I -S -B -X utf8 -c '
WINDOWS = '[ "$OS" = Windows_NT ]'
WINDOWS_PYTHON = (
    'export MSYS2_ARG_CONV_EXCL="*";'
    'if command -v python >/dev/null 2>&1;then set -- python;'
    'elif command -v py >/dev/null 2>&1;then set -- py -3;else exit 0;fi;'
)


def compact_request(text):
    """request.sh uses standalone comment lines and no here-docs or multiline literals."""
    lines = (line.lstrip() for line in text.splitlines())
    return '\n'.join(line for line in lines if line and not line.startswith('#'))


REQUEST = compact_request((ROOT / "request.sh").read_text(encoding="utf-8"))


def sha(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def compact_python(source):
    """Drop syntax comments and only the leading docstring in each Python scope."""
    tree = ast.parse(source)
    for item in ast.walk(tree):
        if isinstance(item, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(item, clean=False) is not None:
                item.body.pop(0)
                if not item.body and not isinstance(item, ast.Module):
                    item.body.append(ast.Pass())
    return ast.unparse(tree)


def module_text(name):
    return compact_python((ROOT / name).read_text(encoding="utf-8"))


def renderer_source():
    # Both modules have a docstring. Remove each before joining their bodies.
    return module_text("renderer.py") + "\n" + module_text("service.py")


def command(prefix, source, windows_only=False):
    compile(source, "<statusLine>", "exec")
    if windows_only:
        shell = WINDOWS + ' || exit 0;' + WINDOWS_PYTHON
    else:
        shell = 'if ' + WINDOWS + ';then\n' + REQUEST + '\n' + WINDOWS_PYTHON + 'else set -- python3;fi;'
    # SessionStart verifies its direct Bash parent. Keep the shell alive until Python exits.
    return prefix + shell + '"$@"' + FLAGS + shlex.quote(source)


def _compress(renderer, worker):
    compressor = zlib.compressobj(9)
    # A standalone renderer can stop at the flush boundary, even on macOS.
    head = compressor.compress(renderer) + compressor.flush(zlib.Z_SYNC_FLUSH)
    rest = compressor.compress(b"\0" + worker) + compressor.flush()
    return head + rest, len(head)


def _split(total, body_size, render_size, render_overhead, hook_overhead):
    # Base85 groups span four bytes / five characters. A split inside a group
    # would couple the two decoders and could corrupt the final renderer byte.
    low, high = (render_size + 3) // 4, body_size // 4
    if low > high:
        raise ValueError("No aligned split can keep the renderer and bootstrap separate")
    balanced = (total + hook_overhead - render_overhead + 5) // 10
    return min(high, max(low, balanced)) * 5


def fragment(renderer=None):
    source = shorten(compact_python(renderer_source() if renderer is None else renderer))
    controller = shorten(module_text("controller.py"))
    # Live handoffs compare the exact watchdog and compressed bootstrap.
    guard = module_text("watchdog.py")
    boot = module_text("bootstrap.py")
    tag = sha("\0".join(("b85-hot-v1", WINDOWS, WINDOWS_PYTHON, FLAGS, REQUEST,
                         source, controller, guard, boot)))[:20]
    abi = sha(guard + REQUEST + WINDOWS + WINDOWS_PYTHON + FLAGS)[:16]
    entry = f"entry({tag!r}, COMMAND_HASH, {guard!r}, RENDER_CODE)"
    worker = (controller + "\n" + entry).encode()
    first = source.encode()
    for code in (guard, worker, first):
        compile(code, "<statusLine>", "exec")

    body, render_size = _compress(first, worker)
    digest = hashlib.sha256(body).hexdigest()
    boot += ('\nbootstrap(expected,digest,blob[:cut])\n'
             'if sys.argv[1:2] == ["watch"]: sys.exit(73)\n')
    compile(boot, "<SessionStart>", "exec")
    # Store the binary controller tail and the compressed loader consecutively.
    # Keeping both variable hashes outside the loader lets a running watchdog
    # compare the exact compressed bootstrap across compatible builds.
    text = base64.b85encode(body + zlib.compress(boot.encode(), 9)).decode("ascii")
    required = (render_size + 3) // 4 * 5

    def status_command(prefix):
        program = (
            'import zlib,base64,hashlib;ccsl_payload="' + prefix + '";'
            f'r=zlib.decompressobj().decompress(base64.b85decode(ccsl_payload[:{required}])[:{render_size}],{len(first)+1});'
            'hashlib.sha256(r).hexdigest()=="' + hashlib.sha256(first).hexdigest() + '" and '
            'exec(compile(r,"<statusLine>","exec"))')
        return command(": ccs_" + tag + "; ", program)

    def start_command(suffix, cut, expected):
        program = (f'import base64,zlib;blob=base64.b85decode("{suffix}");'
                   f'cut={cut};expected="{expected}";digest="{digest}";'
                   f'abi=0x{abi};exec(zlib.decompress(blob[cut:]))')
        return command(": ccs_start_" + tag + "; ", program, True)

    # An empty payload measures the exact shell and quoting overhead. Using the
    # full body size bounds the decimal width of the final binary cut offset.
    pos = _split(len(text), len(body), render_size, len(status_command("").encode("utf-8")),
                 len(start_command("", len(body), "0" * 64).encode("utf-8")))
    render = status_command(text[:pos])
    hook = start_command(text[pos:], len(body) - pos // 5 * 4, sha(render))
    item = dict(matcher="^(startup|resume|fork|clear)$",
                hooks=[dict(type="command", command=hook, timeout=8)])
    return dict(statusLine=dict(type="command", command=render, refreshInterval=1),
                hooks=dict(SessionStart=[item]))


def command_items(part):
    return (
        ("statusLine.command", part["statusLine"]["command"]),
        ("SessionStart", part["hooks"]["SessionStart"][0]["hooks"][0]["command"]),
    )


def warn_command_sizes(part):
    for name, command in command_items(part):
        size = len(command.encode("utf-8"))
        if size >= WARN_BYTES:
            print(
                f"Warning: {name} is {size} UTF-8 bytes (warning threshold {WARN_BYTES}). "
                "Git Bash may truncate it. Run checks/test_bash_length.py on the target Windows system.",
                file=sys.stderr,
            )


def fragment_bytes(part=None):
    if part is None:
        part = fragment()
    warn_command_sizes(part)
    return (json.dumps(part, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def is_managed(item):
    cmds = item.get("hooks", []) if isinstance(item, dict) else []
    return (len(cmds) == 1 and cmds[0].get("type") == "command" and
            bool(MARK.match(cmds[0].get("command", ""))))


def make(initial, renderer=None):
    baseline = copy.deepcopy(initial)
    update = fragment(renderer)
    baseline.setdefault("statusLine", {}).update(update["statusLine"])
    hooks = baseline.setdefault("hooks", {})
    before = hooks.get("SessionStart", [])
    hooks["SessionStart"] = [q for q in before if not is_managed(q)] + update["hooks"]["SessionStart"]
    return baseline


if __name__ == "__main__":
    sys.stdout.buffer.write(fragment_bytes())
