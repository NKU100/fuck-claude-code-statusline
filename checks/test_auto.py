"""Git Bash discovery and wrapped status identity using synthetic process records."""

from pathlib import Path
from unittest import TestCase, main
from unittest.mock import Mock, patch

import controller as app

GIT = Path(r"D:\Tools\Git")
BASH = str(GIT / "usr/bin/bash.exe")
SHIM = str(GIT / "bin/bash.exe")
ALIAS = str(GIT / "bin/../usr/bin/bash.exe")
COMMAND = ": ccs_12345678; printf ok"
KILL = r"C:\Windows\System32\taskkill.exe"


class Discovery(TestCase):
    def identify(self, git=str(GIT / "cmd/git.exe"), direct=False, outer=SHIM, root=123,
                 inner=BASH, outer_cmd=COMMAND, inner_cmd=COMMAND, arg0=None):
        records = {
            10: (inner, 123 if direct else 200, [arg0 or (inner if direct else ALIAS), "-c", inner_cmd]),
            20: (outer, root, [outer, "-c", outer_cmd]),
        }
        with (
            patch("shutil.which", return_value=git),
            patch.object(app, "_open", return_value=20),
            patch.object(app, "_close"),
            patch.object(app, "_parent", side_effect=lambda h: records[h][1]),
            patch.object(app, "_image", side_effect=lambda h: records[h][0]),
            patch.object(app, "_arguments", side_effect=lambda h: records[h][2]),
        ):
            return app.identify_shell(10, 123, COMMAND)

    def test_git_install_matches_direct_or_wrapped_shell(self):
        for sub in ("cmd", "bin", "ucrt64/bin", "mingw64/bin"):
            for direct in (True, False):
                with self.subTest(sub=sub, direct=direct):
                    self.assertEqual(self.identify(git=str(GIT / sub / "git.exe"), direct=direct), BASH)

    def test_unverified_shell_is_ineligible(self):
        for case in [
            dict(git=None), dict(git=r"D:\Other\cmd\git.exe"),
            dict(direct=True, git=r"D:\Other\cmd\git.exe"),
            dict(outer_cmd="echo foo"), dict(inner_cmd=COMMAND + " "), dict(root=444),
            dict(inner=r"D:\foo\usr\bin\bash.exe"), dict(outer=r"D:\foo\bin\bash.exe"),
            dict(direct=True, inner=r"D:\foo\bash.exe"), dict(arg0="bash.exe"), dict(arg0=KILL),
        ]:
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.identify(**case)

    def test_only_the_matching_wrapper_owns_cancellation(self):
        for img, args, expected in [
            (SHIM, [SHIM, "-c", COMMAND], True),
            (SHIM, [SHIM, "-c", COMMAND + " "], False),
            (SHIM, [BASH, "-c", COMMAND], False),
            (SHIM, [SHIM, "-lc", COMMAND], False),
            (r"D:\Other\bin\bash.exe", [SHIM, "-c", COMMAND], False),
        ]:
            scope = app.StatusScope(BASH, COMMAND, KILL)
            scope.service = Mock()
            with (
                self.subTest(img=img, args=args),
                patch.object(app, "_image", return_value=img),
                patch.object(app, "_arguments", return_value=args),
                patch.object(app, "_parent", return_value=123),
                patch.object(scope, "_register") as register,
            ):
                scope.created(123, 201, 21, Mock())
                self.assertEqual(register.called, expected)
                scope.service.assert_not_called()

    def test_pipe_only_for_one_inner_shell_in_the_same_job(self):
        for img, args, parent, job, alive, expected in [
            (BASH, [ALIAS, "-c", COMMAND], 201, True, True, True),
            (BASH, [BASH, "-c", COMMAND], 201, True, True, True),
            (BASH, [ALIAS, "-c", COMMAND], 202, True, True, False),
            (BASH, [ALIAS, "-c", COMMAND], 201, False, True, False),
            (BASH, [ALIAS, "-c", COMMAND], 201, True, False, False),
            (BASH, [ALIAS, "-c", COMMAND + "x"], 201, True, True, False),
            (SHIM, [ALIAS, "-c", COMMAND], 201, True, True, False),
            (BASH, [KILL, "-c", COMMAND], 201, True, True, False),
        ]:
            scope = app.StatusScope(BASH, COMMAND, KILL)
            scope.service = Mock()
            scope.wrapped.add(201)
            entry = app._Render(21, 22)
            with (
                self.subTest(img=img, args=args, parent=parent, job=job, alive=alive),
                patch.object(app, "_image", return_value=img),
                patch.object(app, "_arguments", return_value=args),
                patch.object(app, "_parent", return_value=parent),
                patch.object(app, "in_job", return_value=job),
                patch.object(scope, "lookup", return_value=entry if alive else None),
                patch.object(scope, "_register") as register,
            ):
                scope.created(123, 301, 31, Mock())
                register.assert_not_called()
                self.assertEqual(scope.service.called, expected)
                if expected:
                    self.assertEqual(scope.service.call_args.args[0], 301)
                    scope.created(123, 302, 32, Mock())
                    self.assertEqual(scope.service.call_count, 1)


if __name__ == "__main__":
    main()
