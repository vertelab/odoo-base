# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""No-op migration for cron-task-result-contract.

Every field added in 18.0.2.2.0 is ADDITIVE and NULLABLE:

    cron.task.log:      result_count, result_failed, result_remaining,
                        result_tokens, result_summary, result_json
    cron.task.log.line: a new table

`_auto_init` creates the columns and the table. There is nothing to
backfill and nothing to transform:

- No backfill of the counters. A log record from before this version has no
  result to report — `0` would claim a measurement that was never made
  (design D5). NULL is the honest value.
- No backfill of object rows. The objects of a past run were never captured
  and cannot be reconstructed from the text.
- No data migration for `result_json`. It is empty on old records, which is
  what "no result" means.

The script exists so the version bump is explicit and reviewable, and so a
future non-trivial migration has a place to go. It deliberately does nothing.
"""


def migrate(cr, version):
    """Nothing to migrate — see the module docstring."""
    return
