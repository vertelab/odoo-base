# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""`cron.task.disabled_reason` — a switched-off task must say why (T/51526).

A task that sits in the list with `active = False` and no reason is
indistinguishable from one that was forgotten: eleven tasks were measured in
that state on 2026-12-15. The reason is therefore required by a constraint,
written by the engine when it deactivates a task, and backfilled for the
rows that were already off.
"""

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDisabledReason(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Task = cls.env['cron.task']
        cls.task = cls.Task.create({
            'name': 'Test reason',
            'technical_name': 'test_disabled_reason',
            'model_name': 'cron.task.log',
            'method_name': '_retention_days',
            'cadence': 'hour',
            'module': 'cron_tick',
        })

    def test_disabled_without_reason_raises(self):
        """Writing active=False with no reason is refused."""
        with self.assertRaises(ValidationError):
            self.task.write({'active': False})

    def test_disabled_with_blank_reason_raises(self):
        """Whitespace is not a reason."""
        with self.assertRaises(ValidationError):
            self.task.write({'active': False, 'disabled_reason': '   '})

    def test_disabled_with_reason_is_accepted(self):
        """A reason makes the deactivation valid."""
        self.task.write({
            'active': False, 'disabled_reason': 'Replaced by test_other'})
        self.assertFalse(self.task.active)
        self.assertEqual(self.task.disabled_reason, 'Replaced by test_other')

    def test_active_without_reason_is_accepted(self):
        """An active task needs no reason."""
        self.task.write({'active': False, 'disabled_reason': 'off for test'})
        self.task.write({'active': True})
        self.assertTrue(self.task.active)

    def test_created_inactive_without_reason_raises(self):
        """`create()` validates too — a constraint alone does not fire."""
        with self.assertRaises(ValidationError):
            self.Task.create({
                'name': 'Created off',
                'technical_name': 'test_created_off',
                'model_name': 'cron.task.log',
                'method_name': '_retention_days',
                'cadence': 'hour',
                'module': 'cron_tick',
                'active': False,
            })

    def test_engine_writes_reason_on_auto_deactivation(self):
        """The engine's auto-deactivation sets `disabled_reason` itself.

        Without it the constraint would raise inside `_record_failure` and
        the failure record would be lost — the task would stay active.
        """
        failing = self.Task.create({
            'name': 'Test auto off',
            'technical_name': 'test_auto_off',
            'model_name': 'cron.task.log',
            'method_name': '_no_such_method_here',
            'cadence': 'hour',
            'module': 'cron_tick',
            'max_failures': 1,
        })
        failing._execute(owner='test', trigger='manual')
        failing.invalidate_recordset()
        self.assertFalse(failing.active)
        self.assertTrue(
            (failing.disabled_reason or '').strip(),
            'auto-deactivated task must carry its reason')
        self.assertIn(
            '_no_such_method_here', failing.disabled_reason or '')
