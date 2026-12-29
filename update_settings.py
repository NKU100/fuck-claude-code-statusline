"""Preview, merge, or undo the released statusLine settings. Runs only on request."""
from pathlib import Path
import argparse
import codecs
import copy
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid

FRAGMENT_SHA256 = "c980f92e1937700085f1c3d96c8188956ea0ab297e34be622b8e36b7ffb2a2ba"
MARKER = re.compile(r"^: ccs_start_[a-f0-9]{20}; ")


def fail(message):
    raise ValueError(message)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        fail("配置有重复字段，已停止。")
    return result


def parse(raw):
    try:
        item = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique,
                          parse_constant=lambda _: fail("JSON 数值无效。"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        fail("请先检查配置是否为有效的 UTF-8 JSON。")
    if not isinstance(item, dict):
        fail("配置顶层必须是对象。")
    return item


def load_fragment(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        fail("配置片段校验失败，未写入。")
    return parse(raw)


def managed(item):
    commands = item.get("hooks", []) if isinstance(item, dict) else []
    return (isinstance(commands, list) and len(commands) == 1 and isinstance(commands[0], dict)
            and commands[0].get("type") == "command"
            and bool(MARKER.match(str(commands[0].get("command", "")))))


def starters(obj):
    hooks = obj.get("hooks", {})
    if not isinstance(hooks, dict):
        fail("hooks 字段无效。")
    items = hooks.get("SessionStart", [])
    if not isinstance(items, list):
        fail("SessionStart 字段无效。")
    return items


def merge(obj, part):
    if obj.get("disableAllHooks") or not isinstance(obj.get("statusLine", {}), dict):
        fail("已禁用钩子，或 statusLine 字段无效。")
    if os.name == "nt":
        env = obj.get("env", {})
        bash = env.get("CLAUDE_CODE_GIT_BASH_PATH") if isinstance(env, dict) else None
        if not isinstance(bash, str) or not Path(bash).is_absolute() or Path(bash).name.lower() != "bash.exe" or not Path(bash).is_file():
            fail("请先检查 env.CLAUDE_CODE_GIT_BASH_PATH。")
    out = copy.deepcopy(obj)
    other = [x for x in starters(out) if not managed(x)]
    out.setdefault("hooks", {})["SessionStart"] = other + starters(part)
    out.setdefault("statusLine", {}).update(part["statusLine"])
    return out


def encode(obj, original):
    text = original.decode("utf-8-sig")
    match = re.search(r'(?m)^([ \t]+)"', text)
    indent = match.group(1) if match else 2
    value = json.dumps(obj, indent=indent, ensure_ascii=False, allow_nan=False)
    if text.endswith("\n"):
        value += "\n"
    if "\r\n" in text:
        value = value.replace("\n", "\r\n")
    return value.encode("utf-8-sig" if original.startswith(codecs.BOM_UTF8) else "utf-8")


def checked(path):
    if (path.name != "settings.json" or not path.is_file() or path.is_symlink()
            or path.stat().st_nlink != 1 or path.resolve() != path.absolute()):
        fail("需要一个现有且未链接的 settings.json 文件。")
    return path.read_bytes()


def preview(path, part):
    obj = parse(checked(path))
    return merge(obj, part) != obj


def swap(path, expected, updated):
    parse(updated)
    if checked(path) != expected:
        fail("配置已变化，已停止。")
    suffix = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    backup = path.with_name("settings.json.bak-B1-" + suffix)
    with tempfile.NamedTemporaryFile(prefix=".ccsl-", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(updated)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if temp.read_bytes() != updated or checked(path) != expected or backup.exists():
            fail("写入前检查未通过。")
        if os.name == "nt":
            import ctypes as c
            replace = c.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [c.c_wchar_p] * 3 + [c.c_ulong, c.c_void_p, c.c_void_p]
            replace.restype = c.c_int
            if not replace(str(path), str(temp), str(backup), 0, None, None):
                raise c.WinError(c.get_last_error())
        else:
            fd = os.open(backup, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(expected)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    if backup.read_bytes() != expected or checked(path) != updated:
        fail("写入后校验异常，请核对同目录的备份 " + backup.name)
    return backup


def apply(path, part):
    before = checked(path)
    original = parse(before)
    after = merge(original, part)
    if after == original:
        return None
    return swap(path, before, encode(after, before))


def restore(path, part, backup):
    if (backup.parent.resolve() != path.parent.resolve() or backup.is_symlink()
            or not re.fullmatch(r"settings\.json\.bak-B1-\d{8}-\d{6}-[a-f0-9]{8}", backup.name)):
        fail("请指定此配置同目录下的 B1 备份。")
    raw = backup.read_bytes()
    before = parse(raw)
    expected = merge(before, part)
    current = checked(path)
    obj = parse(current)
    if obj == before:
        return None
    if obj == expected:
        return swap(path, current, raw)
    if (obj.get("statusLine") != expected.get("statusLine")
            or [x for x in starters(obj) if managed(x)] != starters(part)):
        fail("当前状态栏或启动钩子已有其他修改，已停止回滚。")
    if "statusLine" in before:
        obj["statusLine"] = before["statusLine"]
    else:
        obj.pop("statusLine")
    items = [x for x in starters(obj) if not managed(x)]
    old = starters(before)
    for n, x in enumerate(old):
        if managed(x):
            items.insert(n, x)
    if items or "SessionStart" in before.get("hooks", {}):
        obj["hooks"]["SessionStart"] = items
    else:
        obj["hooks"].pop("SessionStart")
    if not obj["hooks"] and "hooks" not in before:
        obj.pop("hooks")
    return swap(path, current, encode(obj, current))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, metavar="PATH",
                        help="existing settings.json (default: CLAUDE_CONFIG_DIR or ~/.claude)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="back up the file and merge the fragment")
    action.add_argument("--restore", metavar="BACKUP", type=Path,
                        help="undo this version using the backup from --apply")
    args = parser.parse_args()
    if args.file is not None:
        path = args.file.absolute()
    else:
        base = Path(os.environ["CLAUDE_CONFIG_DIR"]) if "CLAUDE_CONFIG_DIR" in os.environ else Path.home() / ".claude"
        if not base.is_absolute():
            fail("CLAUDE_CONFIG_DIR 必须是绝对路径，也可以用 --file 指定 settings.json。")
        path = base / "settings.json"
    print(path)
    part = load_fragment(Path(__file__).with_name("settings.fragment.json"), FRAGMENT_SHA256)
    if args.restore:
        backup = restore(path, part, args.restore.absolute())
    elif args.apply:
        backup = apply(path, part)
    else:
        print("已通过只读检查。待合并 statusLine 和 SessionStart，刷新间隔为 1 秒。" if preview(path, part)
              else "已使用这份配置。")
        return
    if backup:
        print("已核对写入结果。原文件备份在", backup)
    else:
        print("内容一致，无需写入。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
