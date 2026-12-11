# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""18.0.2.5.5 — `cron.task.last_result_tokens`.

No backfill. The field mirrors the LATEST run; older runs have no token
value to copy, and a backfill from `cron.task.log` would claim a measurement
for runs that never made one. The column is nullable, so existing rows are
correctly empty until the next run reports tokens.
"""

import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    _logger.info(
        'cron_tick 18.0.2.5.5: last_result_tokens added, no backfill — '
        'the field mirrors the latest run and older runs reported no tokens')
