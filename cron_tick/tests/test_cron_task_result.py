# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""Tests for the run result contract (cron-task-result-contract).

The contract is the conventional return value: a task method may return a
dict with `result`/`metrics`/`objects`, a bare number, or nothing at all.
These tests pin the tolerant interpretation (design D2), the empty-not-zero
rule for the counters (D5/D11), the object rows (D3), the truncation cap
(D4) and the failure rule (D6).

The tasks here call methods on `cron.task.log` and `res.partner` — models
that always exist in a `cron_tick` install — so the tests need no domain
module.
"""

from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class ResultTaskMixin:
    """A task whose method returns a value the test supplies."""

    def _make_task(self, technical_name='result_task'):
        return self.env['cron.task'].create({
            'name': technical_name,
            'technical_name': technical_name,
            'model_name': 'cron.task.log',
            'method_name': '_retention_days',
            'cadence': 'hour',
            'module': 'cron_tick',
        })

    def _run_returning(self, value, task=None):
        """Run a task whose `_run` returns `value`, and return its log."""
        task = task or self._make_task()
        with self._patch_run(value):
            task._execute(owner='test', trigger='manual')
        log = self.env['cron.task.log'].search(
            [('task_id', '=', task.id)], order='id desc', limit=1)
        self.assertTrue(log, 'the run produced no log record')
        return log

    def _patch_run(self, value):
        from unittest import mock
        return mock.patch.object(
            type(self.env['cron.task']), '_run', return_value=value)

    def _patch_run_raising(self, exc):
        from unittest import mock
        return mock.patch.object(
            type(self.env['cron.task']), '_run', side_effect=exc)


class TestParseResult(ResultTaskMixin, TransactionCase):
    """The six return forms of the D2 table (task 5.1)."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['cron.task']
        self.task = self._make_task('parse_task')

    def _parse(self, value):
        return self.task._parse_result(value)

    def test_structured_result_fills_the_counters(self):
        """A conventional dict fills the five counters and keeps metrics."""
        counters, metrics, objects = self._parse({
            'result': {
                'count': 21, 'failed': 3, 'remaining': 143,
                'tokens': 12400, 'summary': '21 measured, 143 remaining',
            },
            'metrics': {'cap': 40},
        })
        self.assertEqual(counters['count'], 21)
        self.assertEqual(counters['failed'], 3)
        self.assertEqual(counters['remaining'], 143)
        self.assertEqual(counters['tokens'], 12400)
        self.assertEqual(counters['summary'], '21 measured, 143 remaining')
        self.assertEqual(metrics['cap'], 40)
        self.assertEqual(objects, [])

    def test_bare_int_is_the_count(self):
        """`37` is a count, nothing else."""
        counters, metrics, objects = self._parse(37)
        self.assertEqual(counters, {'count': 37})
        self.assertEqual(metrics, {})
        self.assertEqual(objects, [])

    def test_none_leaves_everything_empty(self):
        """`None` reports nothing — not zero (D5)."""
        counters, metrics, objects = self._parse(None)
        self.assertEqual(counters, {})
        self.assertEqual(metrics, {})
        self.assertEqual(objects, [])

    def test_false_leaves_everything_empty(self):
        """`False` is not a count of zero."""
        counters, metrics, objects = self._parse(False)
        self.assertEqual(counters, {})
        self.assertEqual(metrics, {})

    def test_unknown_dict_is_preserved_whole(self):
        """A dict without known keys goes to result_json, no counters."""
        counters, metrics, objects = self._parse({'deleted': 4, 'days': 90})
        self.assertEqual(counters, {})
        self.assertEqual(metrics, {'deleted': 4, 'days': 90})
        self.assertEqual(objects, [])

    def test_list_is_preserved_as_raw_data(self):
        """A list is not interpreted — it is kept as raw data."""
        counters, metrics, objects = self._parse([1, 2, 3])
        self.assertEqual(counters, {})
        self.assertEqual(metrics, {'value': [1, 2, 3]})
        self.assertEqual(objects, [])

    def test_unserialisable_value_leaves_raw_data_empty(self):
        """An object that cannot be JSON-encoded is dropped, not raised."""
        counters, metrics, objects = self._parse(object())
        self.assertEqual(counters, {})
        self.assertEqual(metrics, {})
        self.assertEqual(objects, [])

    def test_tokens_coerced_from_string(self):
        """`tokens` is an int; a numeric string is coerced."""
        counters, _, _ = self._parse({'result': {'tokens': '12400'}})
        self.assertEqual(counters['tokens'], 12400)

    def test_uncoercible_token_is_left_empty(self):
        """A token value that is not a number is left out, not zeroed."""
        counters, _, _ = self._parse({'result': {'tokens': 'many'}})
        self.assertNotIn('tokens', counters)

    def test_result_that_is_not_a_dict_is_ignored(self):
        """`result` as a string does not crash the parse."""
        counters, _, _ = self._parse({'result': 'oops'})
        self.assertEqual(counters, {})


class TestResultOnLog(ResultTaskMixin, TransactionCase):
    """The parsed result lands on the log record (tasks 5.1, 5.1b)."""

    def test_structured_result_is_stored(self):
        log = self._run_returning({
            'result': {
                'count': 21, 'failed': 3, 'remaining': 143,
                'tokens': 12400, 'summary': '21 measured, 143 remaining',
            },
            'metrics': {'cap': 40},
        })
        self.assertEqual(log.status, 'ok')
        self.assertEqual(log.result_count, 21)
        self.assertEqual(log.result_failed, 3)
        self.assertEqual(log.result_remaining, 143)
        self.assertEqual(log.result_tokens, 12400)
        self.assertEqual(log.result_summary, '21 measured, 143 remaining')
        self.assertEqual(log.result_json['cap'], 40)

    def test_bare_int_sets_count_only(self):
        log = self._run_returning(37)
        self.assertEqual(log.status, 'ok')
        self.assertEqual(log.result_count, 37)
        self.assertFalse(log.result_failed)
        self.assertFalse(log.result_remaining)
        self.assertFalse(log.result_tokens)

    def test_none_leaves_counters_empty_not_zero(self):
        """The counters are NULL, never 0, when nothing was reported."""
        log = self._run_returning(None)
        self.assertEqual(log.status, 'ok')
        self.assertFalse(log.result_count)
        self.assertFalse(log.result_failed)
        self.assertFalse(log.result_remaining)
        self.assertFalse(log.result_tokens)

    def test_tokens_zero_and_empty_are_distinguishable(self):
        """D11: 0 = measured, no consumption; empty = not measured."""
        measured = self._run_returning({'result': {'tokens': 0}},
                                       task=self._make_task('measured'))
        unmeasured = self._run_returning({'result': {'count': 5}},
                                         task=self._make_task('unmeasured'))
        # The distinction is real in the database, not just in the ORM: one
        # row has 0, the other NULL. (The ORM reads NULL as 0 for an
        # Integer, so the assertion has to be made on the stored value.)
        # `flush_all()` alone does not push a NEW record's values — the
        # create is written immediately, but assert on the ORM first so the
        # cache and the database are known to agree.
        self.assertEqual(measured.result_tokens, 0)
        self.assertFalse(unmeasured.result_tokens)
        self.env.flush_all()
        self.env.cr.execute(
            'SELECT id, result_tokens FROM cron_task_log '
            'WHERE id = %s OR id = %s',
            (measured.id, unmeasured.id))
        stored = dict(self.env.cr.fetchall())
        self.assertEqual(stored[measured.id], 0)
        self.assertIsNone(stored[unmeasured.id])

    def test_unknown_dict_is_kept_without_counters(self):
        """`cron_log_cleanup`-style dict: raw data, no counters (task 6.2)."""
        log = self._run_returning({'deleted': 4, 'days': 90})
        self.assertEqual(log.status, 'ok')
        self.assertFalse(log.result_count)
        self.assertEqual(log.result_json, {'deleted': 4, 'days': 90})


class TestObjectRows(ResultTaskMixin, TransactionCase):
    """One row per object, with the source → target relation (5.2, 5.3)."""

    def setUp(self):
        super().setUp()
        self.Line = self.env['cron.task.log.line']
        # Objects are log rows: they exist in every cron_tick install and
        # are not subject to another module's NOT NULL columns.
        self.partner = self.env['cron.task.log'].create({
            'task_id': self._make_task('object_target_task').id,
            'status': 'ok', 'trigger': 'tick',
        })

    def test_source_and_target_on_one_row(self):
        """`dms.file,17 → ai.okf.concept,4821` is one row, both sides."""
        log = self._run_returning({
            'result': {'count': 1},
            'objects': [{
                'model': 'cron.task.log', 'id': self.partner.id,
                'role': 'created',
                'result': ['cron.task.log', self.partner.id],
            }],
        })
        line = log.log_line_ids
        self.assertEqual(len(line), 1)
        self.assertEqual(line.model, 'cron.task.log')
        self.assertEqual(line.res_id, self.partner.id)
        self.assertEqual(line.role, 'created')
        self.assertEqual(line.result_model, 'cron.task.log')
        self.assertEqual(line.result_id, self.partner.id)

    def test_source_with_two_targets_gives_two_rows(self):
        """One source that produced two targets is two rows."""
        log = self._run_returning({
            'objects': [
                {'model': 'cron.task.log', 'id': self.partner.id,
                 'role': 'created', 'result': ['cron.task.log', 1]},
                {'model': 'cron.task.log', 'id': self.partner.id,
                 'role': 'created', 'result': ['cron.task.log', 2]},
            ],
        })
        self.assertEqual(len(log.log_line_ids), 2)
        self.assertEqual(set(log.log_line_ids.mapped('res_id')),
                         {self.partner.id})
        self.assertEqual(set(log.log_line_ids.mapped('result_id')), {1, 2})

    def test_failed_row_keeps_detail_and_run_stays_ok(self):
        """D6: a partial failure is `ok` with a `failed` row."""
        log = self._run_returning({
            'result': {'count': 2, 'failed': 1},
            'objects': [
                {'model': 'cron.task.log', 'id': self.partner.id,
                 'role': 'created'},
                {'model': 'cron.task.log', 'id': self.partner.id + 9999,
                 'role': 'failed', 'detail': 'a lock timeout'},
            ],
        })
        self.assertEqual(log.status, 'ok')
        self.assertEqual(log.result_failed, 1)
        failed = log.log_line_ids.filtered(lambda l: l.role == 'failed')
        self.assertEqual(len(failed), 1)
        self.assertIn('lock timeout', failed.detail)

    def test_invalid_row_is_dropped_not_fatal(self):
        """A row without model/res_id cannot be stored — it is skipped."""
        log = self._run_returning({
            'objects': [
                {'role': 'created'},  # no model, no id
                {'model': 'cron.task.log', 'id': self.partner.id,
                 'role': 'created'},
            ],
        })
        self.assertEqual(len(log.log_line_ids), 1)

    def test_unknown_role_is_dropped(self):
        log = self._run_returning({
            'objects': [{'model': 'cron.task.log', 'id': self.partner.id,
                         'role': 'pending'}],
        })
        self.assertFalse(log.log_line_ids)


class TestTruncation(ResultTaskMixin, TransactionCase):
    """The cap on object rows (task 3.4)."""

    def _objects(self, count):
        return [{'model': 'cron.task.log', 'id': i + 1, 'role': 'read'}
                for i in range(count)]

    def test_under_the_cap_is_stored_whole(self):
        log = self._run_returning({'objects': self._objects(37)})
        self.assertEqual(len(log.log_line_ids), 37)
        self.assertNotIn('objects_truncated', log.result_json or {})

    def test_over_the_cap_is_truncated_and_marked(self):
        """250 objects with cap 100 → 100 rows + markers."""
        self.env['ir.config_parameter'].sudo().set_param(
            'cron_tick.result_objects_max', '100')
        log = self._run_returning({'objects': self._objects(250)})
        self.assertEqual(len(log.log_line_ids), 100)
        self.assertTrue(log.result_json['objects_truncated'])
        self.assertEqual(log.result_json['objects_count'], 250)

    def test_zero_cap_disables_truncation(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'cron_tick.result_objects_max', '0')
        log = self._run_returning({'objects': self._objects(150)})
        self.assertEqual(len(log.log_line_ids), 150)


class TestFailedRunHasNoResult(ResultTaskMixin, TransactionCase):
    """A run that raised has nothing to report (task 5.4, D6)."""

    def test_failure_leaves_result_empty(self):
        task = self._make_task('failing_result_task')
        with self._patch_run_raising(Exception('boom')):
            task._execute(owner='test', trigger='manual')
        log = self.env['cron.task.log'].search(
            [('task_id', '=', task.id)], order='id desc', limit=1)
        self.assertEqual(log.status, 'error')
        self.assertFalse(log.result_count)
        self.assertFalse(log.result_failed)
        self.assertFalse(log.result_summary)
        self.assertFalse(log.log_line_ids)


class TestRetentionCascade(ResultTaskMixin, TransactionCase):
    """Retention removes the object rows with the log (task 5.5)."""

    def test_cleanup_removes_object_rows(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'cron_tick.log_retention_days', '90')
        log = self._run_returning({
            'objects': [{'model': 'cron.task.log', 'id': 1, 'role': 'read'}],
        })
        self.assertEqual(len(log.log_line_ids), 1)
        # Age the record past the window, then clean up.
        log.sudo().write({
            'run_at': fields.Datetime.now() - timedelta(days=120),
        })
        self.env['cron.task.log']._cron_cleanup()
        self.assertFalse(log.exists())
        self.assertEqual(
            self.env['cron.task.log.line'].search_count(
                [('log_id', '=', log.id)]), 0)


class TestOpenTarget(ResultTaskMixin, TransactionCase):
    """A row opens its object; a deleted object gives a message (task 2.2)."""

    def test_live_object_returns_an_action(self):
        target = self.env['cron.task.log'].create({
            'task_id': self._make_task('open_task').id,
            'status': 'ok', 'trigger': 'tick',
        })
        line = self.env['cron.task.log.line'].create({
            'log_id': target.id,
            'model': 'cron.task.log', 'res_id': target.id, 'role': 'read',
        })
        action = line.action_open_target()
        self.assertEqual(action['res_model'], 'cron.task.log')
        self.assertEqual(action['res_id'], target.id)

    def test_deleted_object_raises_a_readable_error(self):
        # The object row lives on its OWN log record; the object it points
        # at is a second log record, which is then deleted.
        holder = self.env['cron.task.log'].create({
            'task_id': self._make_task('open_task_2').id,
            'status': 'ok', 'trigger': 'tick',
        })
        target = self.env['cron.task.log'].create({
            'task_id': self._make_task('open_task_3').id,
            'status': 'ok', 'trigger': 'tick',
        })
        line = self.env['cron.task.log.line'].create({
            'log_id': holder.id,
            'model': 'cron.task.log', 'res_id': target.id, 'role': 'read',
        })
        target_id = target.id
        target.unlink()
        with self.assertRaises(UserError):
            line.action_open_target()
        # The row itself stays — that is what happened.
        self.assertTrue(line.exists())
        self.assertEqual(line.res_id, target_id)


class TestAccessOnLines(TransactionCase):
    """`base.group_user` reads object rows but cannot create them (2.3)."""

    def _internal_user(self):
        """An internal user with a partner, created without res.partner.

        `res.users.create()` creates a partner, and this test database's
        `res_partner.autopost_bills` is NOT NULL without a default (an
        account module's column, unrelated to cron_tick). Creating the
        partner with that column set explicitly, then the user through the
        ORM, keeps the test focused on the access rule.
        """
        self.env.cr.execute(
            "SELECT nextval('res_partner_id_seq')")
        partner_id = self.env.cr.fetchone()[0]
        self.env.cr.execute("""
            INSERT INTO res_partner
                (id, name, active, autopost_bills, create_uid, write_uid,
                 create_date, write_date)
            VALUES (%s, %s, true, false, 1, 1, now(), now())
        """, (partner_id, 'Cron Line Reader'))
        self.env.invalidate_all()
        return self.env['res.users'].create({
            'name': 'Cron Line Reader',
            'login': 'cron_line_reader_test',
            'partner_id': partner_id,
            'groups_id': [(6, 0, [self.env.ref('base.group_user').id])],
            'company_id': self.env.company.id,
            'company_ids': [(6, 0, [self.env.company.id])],
        })

    def test_internal_user_can_read_but_not_create(self):
        user = self._internal_user()
        log = self.env['cron.task.log'].sudo().create({
            'task_id': self.env['cron.task'].sudo().create({
                'name': 'Access line test',
                'technical_name': 'access_line_test',
                'model_name': 'cron.task.log',
                'method_name': '_retention_days',
                'cadence': 'hour',
            }).id,
            'status': 'ok', 'trigger': 'tick',
        })
        line = self.env['cron.task.log.line'].sudo().create({
            'log_id': log.id, 'model': 'res.partner', 'res_id': 1,
            'role': 'read',
        })
        LineAsUser = self.env['cron.task.log.line'].with_user(user)
        self.assertTrue(LineAsUser.search([('id', '=', line.id)]))
        with self.assertRaises(Exception):
            LineAsUser.create({'log_id': log.id, 'model': 'res.partner',
                               'res_id': 2, 'role': 'read'})
