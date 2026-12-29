"""Exercise only processes started under the disposable test controller."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import controller as app
from test_scope import BASH, SHELL, KILL


class Release(unittest.TestCase):
    def test_finished_render_eventually_reaped_without_exit_event(self):
        rules = app.StatusScope(BASH, SHELL, KILL)
        item = app._Render(21, 22)
        rules.active[88] = item
        with (
            patch.object(app, "_detach", return_value=True),
            patch.object(app, "_close") as close,
            patch.object(app, "_exit_age", side_effect=[None, 0.7]) as age,
            patch.object(app.time, "monotonic", return_value=10) as clock,
        ):
            self.assertTrue(rules.release(88, Mock()))
            rules.poll()
            self.assertIsNone(item.finished)
            rules.poll()
            self.assertAlmostEqual(item.finished, 9.3)
            clock.return_value = 13.31
            rules.poll()
            self.assertFalse(rules.active)
            self.assertFalse(rules.pending)
            self.assertEqual(age.call_count, 2)
            self.assertEqual([c.args[0] for c in close.call_args_list], [21, 22])

    def test_failed_process_query_forgets_render_and_skips_cancellation(self):
        rules = app.StatusScope(BASH, SHELL, KILL)
        rules.active[88] = app._Render(21, 22)
        with (
            patch.object(app, "_detach", return_value=True),
            patch.object(app, "_close") as close,
            patch.object(app, "_exit_age", side_effect=OSError("dead handle")),
        ):
            self.assertTrue(rules.release(88, Mock()))
            rules.poll()
            self.assertIsNone(rules.lookup(88))
            self.assertFalse(rules.pending)
            self.assertEqual(close.call_count, 2)

    def test_retention_uses_process_exit_order_even_if_observed_late(self):
        rules = app.StatusScope(BASH, SHELL, KILL)
        rules.active[88] = app._Render(21, 22)
        rules.active[89] = app._Render(23, 24)
        with (
            patch.object(app, "_close") as close,
            patch.object(app.time, "monotonic", return_value=20) as clock,
        ):
            rules.exited(88, 0.1)
            rules.exited(89, 8)
            self.assertEqual(list(rules.active), [88])
            self.assertEqual([v.args[0] for v in close.call_args_list], [23, 24])
            clock.return_value = 24
            rules.poll()
            self.assertFalse(rules.active)
            self.assertFalse(rules.retired)
            self.assertEqual(close.call_count, 4)

    def test_unregistered_process_cannot_be_released(self):
        rules = app.StatusScope(BASH, SHELL, KILL)
        with patch.object(app, "_detach") as detach:
            self.assertFalse(rules.release(42, Mock()))
            self.assertFalse(rules.pending)
            detach.assert_not_called()

    def test_pid_reuse_after_release_does_not_leave_stale_poll(self):
        rules = app.StatusScope(BASH, SHELL, KILL)
        rules.active[88] = app._Render(21, 22)
        with (
            patch.object(app, "_detach", return_value=True),
            patch.object(app, "_close") as close,
            patch.object(app, "_exit_age", return_value=None),
            patch.object(app, "_parent", return_value=1),
        ):
            self.assertTrue(rules.release(88, Mock()))
            rules.created(55, 88, 34, Mock())
            rules.poll()
            self.assertFalse(rules.pending)
            self.assertFalse(rules.active)
            self.assertEqual(close.call_count, 2)


if __name__ == "__main__":
    unittest.main()
