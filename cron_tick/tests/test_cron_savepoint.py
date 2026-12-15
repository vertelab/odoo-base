# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""A successful task must keep what it wrote.

WHY THESE TESTS EXIST
    `_close_savepoint_safely(sp, rollback=False)` called
    `sp.close(rollback=False)`, but Odoo's `_FlushingSavepoint.close()`
    issues `ROLLBACK TO SAVEPOINT` regardless — the flag only decides
    whether it raises on failure. Measured on ledningssystem 2026-12-11
    with `cr.execute` tracing:

        SAVEPOINT "3ed08aae..."
        ROLLBACK TO SAVEPOINT "3ed08aae..."   <- the task's work, gone
        RELEASE SAVEPOINT "3ed08aae..."

    A successful run lost everything it wrote, while the run log — written
    afterwards in its own savepoint — survived. `ai_okf_index_dirty`
    reported 25 `role='created'` rows with `result_id` and none of the
    concepts existed; `okf_dirty` was never cleared, so the same 25 records
    came back every run.

WHY THE ASSERTIONS OBSERVE SQL
    A run that rolls back its own work still reports `status='ok'` — that
    is exactly what the defect produced. The only honest check is the
    statements the engine issues, so the tests trace `cr.execute`.
"""

import logging
from unittest import mock

from odoo.tests.common import TransactionCase

_logger = logging.getLogger(__name__)


class SavepointTracer:
    """Record the savepoint statements the engine issues."""

    def __init__(self, cr):
        self.cr = cr
        self.statements = []
        self._original = cr.execute

    def __enter__(self):
        original = self._original

        def traced(query, params=None, *args, **kwargs):
            text = str(query)
            upper = text.upper()
            if 'SAVEPOINT' in upper:
                if 'ROLLBACK TO' in upper:
                    self.statements.append('ROLLBACK')
                elif 'RELEASE' in upper:
                    self.statements.append('RELEASE')
                elif upper.strip().startswith('SAVEPOINT'):
                    self.statements.append('SAVEPOINT')
            return original(query, params, *args, **kwargs)

        self.cr.execute = traced
        return self

    def __exit__(self, *exc):
        self.cr.execute = self._original
        return False


class TestSavepointRelease(TransactionCase):
    """A successful run releases; a failing run rolls back."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Task = cls.env['cron.task']

    def _make_task(self, technical_name, model_name, method_name):
        return self.Task.create({
            'name': technical_name,
            'technical_name': technical_name,
            'model_name': model_name,
            'method_name': method_name,
            'cadence': 'hour',
            'module': 'cron_tick',
        })

    def test_success_path_never_issues_rollback_to_savepoint(self):
        """The success path must not contain ROLLBACK before RELEASE."""
        task = self._make_task(
            'probe_release', 'cron.task.log', '_retention_days')

        with SavepointTracer(self.env.cr) as tracer:
            result = task._execute(owner='test', trigger='manual')

        self.assertEqual(result['status'], 'ok')
        _logger.info('SAVEPOINT TRACE: %s', tracer.statements)
        self.assertIn(
            'RELEASE', tracer.statements,
            'the success path must release the savepoint: %s'
            % tracer.statements)
        self.assertNotIn(
            'ROLLBACK', tracer.statements,
            'the success path must NOT roll back — that discards the '
            'task\'s work: %s' % tracer.statements)

    def test_successful_task_keeps_what_it_wrote(self):
        """A record created by the task still exists after the run."""
        marker = 'savepoint-probe-%s' % id(self)

        def _create(self_):
            self.env['cron.task.log'].sudo().create({
                'task_id': task.id,
                'task_name': marker,
                'status': 'ok',
                'trigger': 'manual',
            })
            return 1

        task = self._make_task(
            'probe_keeps', 'cron.task', '_retention_days')

        with mock.patch.object(
                type(self.Task), '_retention_days', _create, create=True):
            result = task._execute(owner='test', trigger='manual')

        self.assertEqual(result['status'], 'ok')
        self.assertTrue(
            self.env['cron.task.log'].search_count(
                [('task_name', '=', marker)]),
            'the record the task created was discarded by the savepoint '
            'cleanup')

    def test_failure_path_still_rolls_back(self):
        """A failing task's partial work is discarded, as before."""
        marker = 'savepoint-fail-%s' % id(self)

        def _create_then_raise(self_):
            self.env['cron.task.log'].sudo().create({
                'task_id': task.id,
                'task_name': marker,
                'status': 'ok',
                'trigger': 'manual',
            })
            raise ValueError('boom')

        task = self._make_task(
            'probe_rolls_back', 'cron.task', '_retention_days')

        with mock.patch.object(
                type(self.Task), '_retention_days',
                _create_then_raise, create=True):
            result = task._execute(owner='test', trigger='manual')

        self.assertEqual(result['status'], 'error')
        self.assertFalse(
            self.env['cron.task.log'].search_count(
                [('task_name', '=', marker)]),
            'a failed run must not keep its partial work')

    def test_release_rejects_an_unexpected_savepoint_name(self):
        """An unexpected name is refused, not interpolated into SQL."""
        task = self._make_task(
            'probe_name', 'cron.task.log', '_retention_days')

        class _FakeSp:
            closed = False
            name = 'not-a-uuid; DROP TABLE cron_task_log; --'

        released = task._release_savepoint(_FakeSp())
        self.assertFalse(
            released, 'an unexpected savepoint name must not be released')

    def test_a_raising_flush_does_not_discard_the_work(self):
        """A broken flush must not turn the release into a rollback.

        This is the actual production failure: `_FlushingSavepoint._close()`
        flushes when asked not to roll back, and a raising flush (missing
        filestore file) sets `rollback = True` in its `finally`. The task's
        work is discarded while the run reports `ok`.
        """
        marker = 'savepoint-flush-%s' % id(self)

        def _create(self_):
            self.env['cron.task.log'].sudo().create({
                'task_id': task.id,
                'task_name': marker,
                'status': 'ok',
                'trigger': 'manual',
            })
            return 1

        task = self._make_task(
            'probe_flush', 'cron.task', '_retention_days')

        # The flush must fail ONLY during the savepoint cleanup, not while
        # the task writes — otherwise the task itself fails, which is a
        # different (and correct) outcome. `_release_savepoint` flushes
        # first, so the counter lets the task's own writes through.
        calls = {'n': 0}
        real_flush = type(self.env.cr).flush

        def _raising_flush(cr):
            calls['n'] += 1
            if calls['n'] > 1:
                raise FileNotFoundError('filestore file is gone')
            return real_flush(cr)

        with mock.patch.object(
                type(self.Task), '_retention_days', _create, create=True), \
             mock.patch.object(type(self.env.cr), 'flush', _raising_flush):
            result = task._execute(owner='test', trigger='manual')

        self.assertEqual(
            result['status'], 'ok',
            'a flush failure is not the task\'s failure')
        self.assertTrue(
            self.env['cron.task.log'].search_count(
                [('task_name', '=', marker)]),
            'a raising flush must not discard the task\'s work')

    def test_a_task_that_committed_keeps_its_work(self):
        """A COMMIT inside the task removes the savepoint — not the work.

        MEASURED 2026-12-15 on ledningssystem: `ai_okf_index_dirty` runs a
        nested `coworker.run()`, whose checkpoint callback calls
        `cr.commit()` (`ai_coworker.py:5839 _commit_checkpoint`, reached via
        `loop.py:376 _checkpoint`). A COMMIT destroys every savepoint in the
        transaction, so the engine's `RELEASE SAVEPOINT "<uuid>"` answers
        `InvalidSavepointSpecification: does not exist`.

        Before the fix the engine read "no savepoint" as "cleanup failed",
        called `_abandon_transaction()` -> `cr.rollback()`, and discarded
        everything written after the commit. The run reported `ok` while the
        writes were gone: 38 identical `OKF: indexed dms.directory,134` in a
        row, the logged concept ids absent from the database.

        The simulation raises `InvalidSavepointSpecification` on the RELEASE
        only — the transaction stays alive, which is exactly the state a
        COMMIT leaves behind (PostgreSQL answers normally, it has simply
        forgotten the savepoint).
        """
        import psycopg2.errors

        marker = 'savepoint-committed-%s' % id(self)

        def _create(self_):
            self.env['cron.task.log'].sudo().create({
                'task_id': task.id,
                'task_name': marker,
                'status': 'ok',
                'trigger': 'manual',
            })
            return 1

        task = self._make_task(
            'probe_committed', 'cron.task', '_retention_days')

        real_execute = type(self.env.cr).execute
        abandon_calls = []

        def _forbidden_abandon(self_):
            # Inside a test `cr.rollback` is patched to Odoo's `forbidden`,
            # so `_abandon_transaction` returns without doing anything and
            # the write survives even on the OLD code. Asserting the CALL is
            # therefore the only honest check here.
            abandon_calls.append(True)

        def _execute_without_savepoint(cr, query, params=None, *a, **k):
            if str(query).upper().startswith('RELEASE SAVEPOINT'):
                raise psycopg2.errors.InvalidSavepointSpecification(
                    'savepoint does not exist')
            return real_execute(cr, query, params, *a, **k)

        with mock.patch.object(
                type(self.Task), '_retention_days', _create, create=True), \
             mock.patch.object(
                 type(self.env.cr), 'execute', _execute_without_savepoint), \
             mock.patch.object(
                 type(self.Task), '_abandon_transaction',
                 _forbidden_abandon, create=True):
            result = task._execute(owner='test', trigger='manual')

        self.assertEqual(
            result['status'], 'ok',
            'a missing savepoint is not the task\'s failure')
        self.assertFalse(
            abandon_calls,
            'the engine abandoned a LIVE transaction because the savepoint '
            'was gone — that is the defect: a COMMIT inside the task made '
            'the writes durable, and rollback() threw them away')
        self.assertTrue(
            self.env['cron.task.log'].search_count(
                [('task_name', '=', marker)]),
            'a COMMIT inside the task made the writes durable — the engine '
            'must not roll them away afterwards')

    def test_a_dead_transaction_is_still_abandoned(self):
        """A dead transaction is a real cleanup failure — abandon it.

        The two states look alike from the savepoint's point of view (both
        answer `InvalidSavepointSpecification`) but demand different
        handling: a live transaction has nothing to recover, a dead one
        must go through `_abandon_transaction()` or the connection stays in
        `InFailedSqlTransaction`.
        """
        task = self._make_task(
            'probe_dead', 'cron.task.log', '_retention_days')

        import psycopg2.extensions as ext

        class _DeadCnxn:
            def get_transaction_status(self):
                return ext.TRANSACTION_STATUS_INERROR

        class _FakeSp:
            closed = False
            name = '00000000-0000-0000-0000-000000000000'

        with mock.patch.object(self.env.cr, '_cnx', _DeadCnxn()):
            self.assertFalse(task._transaction_is_alive())
            self.assertFalse(
                task._release_savepoint(_FakeSp()),
                'a dead transaction must be abandoned, not kept')


class TestLastResultTokens(TransactionCase):
    """`cron.task.last_result_tokens` follows the latest run (design D3)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Task = cls.env['cron.task']

    def _task(self, name):
        return self.Task.create({
            'name': name,
            'technical_name': name,
            'model_name': 'cron.task.log',
            'method_name': '_retention_days',
            'cadence': 'hour',
            'module': 'cron_tick',
        })

    def _run_returning(self, value, task):
        with mock.patch.object(
                type(self.Task), '_run', lambda self_: value):
            return task._execute(owner='test', trigger='manual')

    def test_a_run_that_measured_tokens_updates_the_task(self):
        task = self._task('probe_tokens')
        result = self._run_returning(
            {'result': {'count': 1, 'tokens': 12400}}, task)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(task.last_result_tokens, 12400)

    def test_a_run_without_a_measurement_leaves_it_empty(self):
        task = self._task('probe_no_tokens')
        self._run_returning({'result': {'count': 1}}, task)
        self.assertFalse(
            task.last_result_tokens,
            'the field must be empty, not 0 — 0 claims a measurement')

    def test_the_field_follows_the_latest_run(self):
        task = self._task('probe_follows')
        self._run_returning({'result': {'tokens': 12400}}, task)
        self.assertEqual(task.last_result_tokens, 12400)
        self._run_returning({'result': {'tokens': 800}}, task)
        self.assertEqual(task.last_result_tokens, 800)

    def test_a_zero_measurement_is_stored_as_zero(self):
        task = self._task('probe_zero')
        self._run_returning({'result': {'tokens': 0}}, task)
        self.assertEqual(
            task.last_result_tokens, 0,
            '0 is a measurement: the run was made and consumed nothing')
