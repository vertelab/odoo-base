# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""18.0.2.6.0 — `cron.task.disabled_reason`.

`disabled_reason` becomes required when `active` is False, so every task
that is already switched off needs a reason — otherwise the next write to
the record would raise on a constraint the data was never given a chance
to satisfy.

The reason is DERIVED from what the row already carries, never invented:

1. `failure_count >= max_failures` — the engine switched it off. The reason
   names the streak length and quotes `last_error`. When `last_error` is
   empty (the engine measured 10 error runs with no text, e.g.
   `bifrost_measured_fields`) the reason says so instead of pretending.
2. Another task has the same `model_name` + `method_name` — the record is a
   duplicate of a live task, and the reason names it. Also derived: the
   duplicate relation is in the data, not in this script.
3. Otherwise the row was switched off by hand and nothing in the row says
   why — the reason states exactly that ("no reason recorded — investigate")
   rather than a guess.

Idempotent: only rows with an empty `disabled_reason` are touched.
"""

import logging

_logger = logging.getLogger(__name__)

AUTO = (
    'Switched off automatically after %(count)s consecutive failures. '
    'Last error: %(error)s'
)
AUTO_NO_TEXT = (
    'Switched off automatically after %(count)s consecutive failures '
    '(no error text was recorded)'
)
DUPLICATE = (
    'Duplicate of %(other)s — same model and method (%(model)s.%(method)s). '
    'Switched off by hand.'
)
UNKNOWN = (
    'Switched off by hand, no reason recorded — investigate why and fill '
    'this in.'
)


def migrate(cr, version):
    if not version:
        return

    cr.execute(
        """
        SELECT t.id, t.technical_name, t.failure_count, t.max_failures,
               t.last_error, t.model_name, t.method_name
          FROM cron_task t
         WHERE NOT t.active
           AND (t.disabled_reason IS NULL OR btrim(t.disabled_reason) = '')
         ORDER BY t.id
        """)
    rows = cr.fetchall()
    if not rows:
        _logger.info(
            'cron_tick 18.0.2.6.0: no inactive task lacked a reason — '
            'nothing to backfill')
        return

    # Same model+method among the tasks that are still running: that is the
    # duplicate relation, read from the table rather than assumed.
    cr.execute(
        """
        SELECT model_name, method_name, technical_name
          FROM cron_task
         WHERE active
         ORDER BY id
        """)
    active_pairs = {}
    for model_name, method_name, technical_name in cr.fetchall():
        active_pairs.setdefault((model_name, method_name), technical_name)

    filled = 0
    for (task_id, technical_name, failure_count, max_failures, last_error,
         model_name, method_name) in rows:
        error_text = (last_error or '').strip()
        if failure_count and max_failures and failure_count >= max_failures:
            if error_text:
                reason = AUTO % {
                    'count': failure_count, 'error': error_text[:500]}
            else:
                reason = AUTO_NO_TEXT % {'count': failure_count}
        elif active_pairs.get((model_name, method_name)):
            reason = DUPLICATE % {
                'other': active_pairs[(model_name, method_name)],
                'model': model_name, 'method': method_name}
        else:
            reason = UNKNOWN

        cr.execute(
            'UPDATE cron_task SET disabled_reason = %s WHERE id = %s',
            (reason, task_id))
        filled += 1
        _logger.info(
            'cron_tick 18.0.2.6.0: %s — reason derived from the row',
            technical_name)

    _logger.info(
        'cron_tick 18.0.2.6.0: disabled_reason filled on %s inactive task(s)',
        filled)
