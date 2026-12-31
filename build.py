"""Rebuild or check the files shipped with this checkout. Never load a user profile."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
SOURCES = (
    "source/assemble_config.py",
    "source/bootstrap.py",
    "source/compact_names.py",
    "source/controller.py",
    "source/launch_checks.py",
    "source/renderer.py",
    "source/request.sh",
    "source/service.py",
    "source/watchdog.py",
)
FRAGMENT = "settings.fragment.json"
UPDATER = "update_settings.py"
MANIFEST = "SHA256SUMS.txt"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def manifest(fragment, updater):
    files = {name: (ROOT / name).read_bytes() for name in (*SOURCES, "build.py")}
    files.update({FRAGMENT: fragment, UPDATER: updater})
    return "".join(f"{sha256(data)}  {name}\n" for name, data in sorted(files.items())).encode("ascii")


def verify_distribution():
    # A different Python or zlib build can reproduce the code without matching its bytes.
    expected = manifest((ROOT / FRAGMENT).read_bytes(), (ROOT / UPDATER).read_bytes())
    if (ROOT / MANIFEST).read_bytes() != expected:
        raise ValueError("The checkout does not match SHA256SUMS.txt. Check for edits or line-ending changes.")


def generated_files():
    sys.path.insert(0, str(ROOT / "source"))
    import assemble_config
    import launch_checks

    part = assemble_config.fragment()
    data = assemble_config.fragment_bytes(part)
    launch_checks.check_launches(part)
    updater, count = re.subn(
        rb'(?m)^FRAGMENT_SHA256 = "[0-9a-f]{64}"$',
        f'FRAGMENT_SHA256 = "{sha256(data)}"'.encode("ascii"),
        (ROOT / UPDATER).read_bytes(),
    )
    if count != 1:
        raise ValueError("Expected one FRAGMENT_SHA256 assignment in update_settings.py")
    return {FRAGMENT: data, UPDATER: updater, MANIFEST: manifest(data, updater)}


def replace(path, data):
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix=".ccsl-", delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_bytes(data)
        if path.is_file():
            temp.chmod(path.stat().st_mode & 0o777)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="compare with a fresh build (default)")
    mode.add_argument("--write", action="store_true", help="update the fragment, installer digest and checksums")
    args = parser.parse_args()
    outputs = generated_files()
    changed = []
    for name, data in outputs.items():
        path = ROOT / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError(f"Expected a regular unlinked file for {name}")
        if not path.exists() or path.read_bytes() != data:
            changed.append(name)
    if changed and not args.write:
        print("Build differs from " + ", ".join(changed), file=sys.stderr)
        return 1
    for name in changed:
        replace(ROOT / name, outputs[name])
        print(f"Updated {name}")
    verify_distribution()
    print(f"Verified {FRAGMENT}  {sha256(outputs[FRAGMENT])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(str(error))
