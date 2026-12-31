"""Read both embedded parts independently, without executing either command."""

import ast
import base64
from contextlib import redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tokenize
import unittest
from unittest.mock import patch
import zlib

import assemble_config as builder


def published():
    path = Path(__file__).resolve().parent.parent / "settings.fragment.json"
    return json.loads(path.read_bytes()) if path.is_file() else builder.fragment()


def tree(text):
    return ast.parse(text, feature_version=(3, 10))


def python_entry(cmd):
    return shlex.split(cmd.split(builder.FLAGS, 1)[1])[0]


def assignments(source):
    return {
        node.targets[0].id: node.value for node in tree(source).body if isinstance(node, ast.Assign)
    }


def original(name):
    code = tree((builder.ROOT / name).read_bytes())
    if ast.get_docstring(code) is not None:
        code.body.pop(0)
    return code


def commands(part):
    return part["statusLine"]["command"], part["hooks"]["SessionStart"][0]["hooks"][0]["command"]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Stream(unittest.TestCase):
    def compare_source(self, actual, expected):
        self.assertEqual(ast.dump(actual), ast.dump(expected))

    def compare_shortened(self, actual, expected):
        import compact_names

        # The payload contains no symbol table. Recreate the plan from the readable
        # sources and reverse only its identifier substitutions before comparison.
        maps = compact_names.plan(expected)
        inverse = [{short: long for long, short in mapping.items()} for mapping in maps]
        compact_names.rename(actual, inverse)
        self.compare_source(actual, expected)

    def verify(self, part):
        status, hook = commands(part)
        self.assertEqual(part["statusLine"]["refreshInterval"], 1)
        self.assertTrue(status.isascii() and hook.isascii())
        tag = status.split(";")[0].split("_")[-1]
        self.assertTrue(hook.startswith(": ccs_start_" + tag + "; "))
        a, b = python_entry(status), python_entry(hook)
        prefix = ast.literal_eval(assignments(a)["ccsl_payload"])
        args = assignments(b)
        self.assertIn("blob", args, "expected one Base85 envelope with a binary tail")
        self.assertEqual(ast.unparse(args["blob"].func), "base64.b85decode")
        suffix = ast.literal_eval(args["blob"].args[0])
        cut = ast.literal_eval(args["cut"])
        self.assertEqual(ast.literal_eval(args["expected"]), sha(status.encode()))
        self.assertEqual(len(prefix) % 5, 0)
        x, y = base64.b85decode(prefix), base64.b85decode(suffix)
        self.assertEqual(x + y, base64.b85decode(prefix + suffix))
        self.assertEqual(base64.b85encode(x + y).decode("ascii"), prefix + suffix)
        self.assertTrue(0 < cut < len(y))
        boot = zlib.decompressobj()
        bootstrap = boot.decompress(y[cut:]).decode("utf-8")
        self.assertTrue(boot.eof and not boot.unused_data)
        module = tree(bootstrap)
        self.compare_source(
            module.body.pop(), tree('if sys.argv[1:2] == ["watch"]: sys.exit(73)').body[0]
        )
        invoke = module.body.pop().value
        self.assertEqual(invoke.func.id, "bootstrap")
        self.assertEqual(invoke.args[0].id, "expected")
        self.assertEqual(ast.unparse(invoke.args[2]), "blob[:cut]")
        self.compare_source(module, original("bootstrap.py"))
        stream = x + y[:cut]
        self.assertEqual(invoke.args[1].id, "digest")
        self.assertEqual(ast.literal_eval(args["digest"]), sha(stream))
        reader = zlib.decompressobj()
        plain = reader.decompress(stream)
        self.assertTrue(reader.eof and not reader.unused_data)
        render, worker = plain.split(b"\0", 1)
        self.assertIn(sha(render), a)
        self.assertTrue(zlib.decompressobj().decompress(x).startswith(render))
        wanted = original("renderer.py")
        wanted.body.extend(original("service.py").body)
        self.compare_shortened(tree(render), wanted)
        controller = tree(worker)
        start = controller.body.pop().value
        self.assertEqual(start.func.id, "entry")
        self.assertEqual(ast.literal_eval(start.args[0]), tag)
        self.assertEqual(start.args[1].id, "COMMAND_HASH")
        self.assertEqual(start.args[3].id, "RENDER_CODE")
        guard = ast.literal_eval(start.args[2])
        protocol = guard + builder.REQUEST + builder.WINDOWS + builder.WINDOWS_PYTHON + builder.FLAGS
        self.assertEqual(ast.literal_eval(args["abi"]), int(builder.sha(protocol)[:16], 16))
        self.compare_source(tree(guard), original("watchdog.py"))
        self.compare_shortened(controller, original("controller.py"))
        for code in (a, b, bootstrap, guard, render.decode("utf-8"), worker.decode("utf-8")):
            tokens = tokenize.generate_tokens(io.StringIO(code).readline)
            self.assertFalse(any(t.type == tokenize.COMMENT for t in tokens))
            for node in ast.walk(tree(code)):
                if isinstance(
                    node, (ast.Module, ast.ClassDef, ast.AsyncFunctionDef, ast.FunctionDef)
                ):
                    self.assertIsNone(ast.get_docstring(node))
        return stream + y[cut:]

    def test_shipped_commands_match_their_sources(self):
        self.verify(published())

    def test_cli_emits_only_the_matching_settings_fragment(self):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                "-X",
                "utf8",
                str(builder.ROOT / "assemble_config.py"),
            ],
            input=b"",
            capture_output=True,
            check=True,
            timeout=15,
        )
        part = json.loads(result.stdout)
        self.assertEqual(part, builder.fragment())
        if all(len(cmd.encode("utf-8")) < 8000 for cmd in commands(part)):
            self.assertEqual(result.stderr, b"")

    def test_one_encode_call_for_the_entire_binary_stream(self):
        with patch.object(base64, "b85encode", wraps=base64.b85encode) as encode:
            built = builder.fragment()
        self.assertEqual(encode.call_count, 1)
        self.assertEqual(encode.call_args.args[0], self.verify(built))

    def test_comments_do_not_change_the_package(self):
        source = builder.renderer_source()
        self.assertEqual(
            builder.fragment(), builder.fragment(renderer="# note\n" + source + "\n# note\n")
        )

    def test_documents_are_removed_from_scopes_not_strings(self):
        source = '''
"""module doc"""
class C:
    """class doc"""
    def f(self):
        """method doc"""
async def unused():
    """async doc"""
def useful():
    """function doc"""
    return "keep # here"  # remove me
s = """line 1
# data, not a comment"""
'''
        code = builder.compact_python(source)
        compile(code, "<scope test>", "exec")
        self.assertNotIn(" doc", code)
        self.assertNotIn("remove me", code)
        self.assertIn("keep # here", code)
        self.assertIn("# data, not a comment", code)

    def test_shell_has_no_duplicate_dispatch_or_indentation(self):
        status, hook = commands(builder.fragment())
        for cmd in status, hook:
            shell = cmd.split(builder.FLAGS, 1)[0]
            self.assertEqual(shell.count("Windows_NT"), 1)
            self.assertEqual(shell.count("MSYS2_ARG_CONV_EXCL"), 1)
            self.assertFalse(
                any(not s or s != s.lstrip() or s.startswith("#") for s in shell.splitlines())
            )
            self.assertIn("set -- py -3", shell)
        self.assertNotIn("python3", hook.split(builder.FLAGS, 1)[0])
        self.assertIn("set -- python3", status)
        self.assertLess(status.index("exec 3<>"), status.index("command -v python"))
        self.assertIn("printf", status)
        self.assertIn("read -r", status)

    def test_base85_split_handles_all_partial_final_groups(self):
        for size in range(65, 73):
            for render in range(13, 17):
                data = bytes(range(size))
                text = base64.b85encode(data)
                pos = builder._split(len(text), size - 13, render, 20, 25)
                self.assertEqual(pos % 5, 0)
                prefix = base64.b85decode(text[:pos])
                self.assertLessEqual(render, len(prefix))
                self.assertLessEqual(len(prefix), size - 13)
                self.assertEqual(prefix + base64.b85decode(text[pos:]), data)
                self.assertLessEqual(abs(20 + pos - (25 + len(text) - pos)), 5)

    def test_large_renderer_stays_in_the_status_prefix(self):
        # The renderer alone needs 1,551 whole Base85 groups.
        self.assertEqual(builder._split(10000, 7000, 6201, 50, 50), 7755)

    def test_split_rejects_a_group_that_would_enter_the_bootstrap(self):
        with self.assertRaises(ValueError):
            builder._split(10000, 6203, 6201, 50, 50)

    def test_request_literals_survive_compaction(self):
        self.assertEqual(
            builder.compact_request('\n    # omit\n  echo "# literal"\n\n'), 'echo "# literal"'
        )

    def test_warning_counts_utf8_bytes_and_does_not_reject_long_commands(self):
        part = builder.fragment()
        part["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "true"
        for size in (7801, 7999, 8000, 8001, 8186, 8187, 12000):
            with self.subTest(size=size):
                part["statusLine"]["command"] = ": 中" + "x" * (size - 5)
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    builder.warn_command_sizes(part)
                if size < 8000:
                    self.assertEqual(stderr.getvalue(), "")
                else:
                    self.assertIn("statusLine.command", stderr.getvalue())
                    self.assertIn(str(size), stderr.getvalue())
                    self.assertIn("Git Bash", stderr.getvalue())

    def test_builder_does_not_enforce_a_guessed_windows_command_line(self):
        # This shell comment grows when quoted for Windows. The builder has no target path.
        prefix = "#" + '"' * 16_384 + "\n"
        for windows_only in (False, True):
            with self.subTest(windows_only=windows_only):
                cmd = builder.command(prefix, "pass", windows_only=windows_only)
                self.assertTrue(cmd.startswith(prefix))
                self.assertEqual(python_entry(cmd), "pass")


if __name__ == "__main__":
    unittest.main()
