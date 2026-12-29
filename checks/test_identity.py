"""Negative and resource lifetime tests. No real process is opened here."""

from contextlib import ExitStack
from unittest import TestCase, main
from unittest.mock import Mock, patch

import controller as app

BASH = r"C:\Program Files\Git\usr\bin\bash.exe"
TASKKILL = r"C:\Windows\System32\taskkill.exe"
COMMAND = ": ccs_1a4f25cd; printf ok"


class IdentityTests(TestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.scope = app.StatusScope(BASH, COMMAND, TASKKILL)
        self.emit = Mock()
        self.parent = self.mock_app("_parent", return_value=101)
        self.image = self.mock_app("_image", return_value=TASKKILL)
        self.arguments = self.mock_app(
            "_arguments", return_value=[TASKKILL, "/PID", "202", "/T", "/F"]
        )
        self.open = self.mock_app("_open", return_value=12)
        self.close = self.mock_app("_close")
        self.same = self.mock_app("_same_object", return_value=True)
        self.cancel = self.mock_app("_cancel_job", return_value=True)
        self.ack = self.patches.enter_context(patch.object(app._winapi, "TerminateProcess"))
        self.clock = self.patches.enter_context(patch.object(app.time, "monotonic", return_value=1))
        self.render = app._Render(10, 11)
        self.scope.active[202] = self.render

    def mock_app(self, name, **kwargs):
        return self.patches.enter_context(patch.object(app, name, **kwargs))

    def check_native(self):
        self.scope.created(101, 303, 33, self.emit)
        self.cancel.assert_not_called()
        self.ack.assert_not_called()
        self.assertEqual(self.emit.call_args.args[0], "native")

    def test_unrelated_descendant_never_intercepted(self):
        self.parent.return_value = 404
        self.scope.created(101, 303, 33, self.emit)
        self.image.assert_not_called()
        self.cancel.assert_not_called()
        self.ack.assert_not_called()

    def test_missing_command_line_is_native(self):
        self.arguments.return_value = []
        self.check_native()
        self.open.assert_not_called()

    def test_reused_pid_is_native(self):
        self.same.return_value = False
        self.check_native()
        self.close.assert_called_once_with(12)

    def test_unavailable_target_is_native(self):
        self.open.return_value = None
        self.check_native()

    def test_failed_cancellation_never_reports_success(self):
        self.cancel.side_effect = OSError("synthetic job failure")
        self.scope.created(101, 303, 33, self.emit)
        self.ack.assert_not_called()
        self.assertEqual(self.emit.call_args.args[0], "fallback")

    def test_late_request_bounded_by_retention(self):
        self.scope.exited(202)
        self.clock.return_value = 4.99
        self.assertIs(self.scope.lookup(202), self.render)
        self.clock.return_value = 5
        self.check_native()
        self.assertFalse(self.scope.active)
        self.assertFalse(self.scope.retired)
        self.assertEqual([call.args[0] for call in self.close.call_args_list], [12, 10, 11])

    def test_retired_queue_bounded_even_with_rapid_refresh(self):
        self.scope.exited(202)
        for pid in range(1000, 1050):
            self.scope.active[pid] = app._Render(2 * pid, 2 * pid + 1)
            self.scope.exited(pid)
        self.assertEqual(len(self.scope.retired), 16)
        self.assertEqual(len(self.scope.active), 16)
        self.scope.close()
        self.assertEqual(self.close.call_count, 102)
        self.assertFalse(self.scope.retired)
        self.assertFalse(self.scope.active)

    def test_reused_number_does_not_expire_a_new_render(self):
        self.scope.exited(202)
        self.parent.return_value = 404
        self.scope.created(101, 202, 44, self.emit)
        self.assertNotIn(202, self.scope.active)
        newer = app._Render(90, 91)
        self.scope.active[202] = newer
        self.clock.return_value = 20
        self.assertIs(self.scope.lookup(202), newer)
        self.assertEqual([call.args[0] for call in self.close.call_args_list], [10, 11, 12])


if __name__ == "__main__":
    main()
