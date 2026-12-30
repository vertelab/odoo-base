# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

"""cron.task.log.line — one row per object a run touched.

WHY A ROW PER OBJECT
    A run that indexes 37 documents, syncs 164 minions or creates 4 monthly
    summaries leaves the same trace as one that did nothing: "Ran in 340
    ms." The counters on `cron.task.log` say HOW MANY; this model says WHICH
    — and, when the object produced something, WHAT it became.

SOURCE → TARGET ON ONE ROW (design D3)
    `model`/`res_id` is the object the run acted on. `result_model`/
    `result_id` is what it produced, when it produced something. Keeping both
    on the same row preserves the transformation: "dms.file,17 became
    ai.okf.concept,4821" is answerable; two separate facts would lose the
    link.

    `read`, `updated` (in place) and `deleted` produce no target — their
    `result_model`/`result_id` stay empty.

NO REFERENCE FIELD (design D3)
    `fields.Reference` needs a `selection` to render `display_name`, and a
    dynamic selection over the registry is expensive. The link is built with
    the target model's own `get_formview_action()` instead, so the model's
    view and access rules apply. A row whose object was deleted stays in the
    list — that is what happened — and opening it fails with a message, not
    a traceback.

RETENTION
    `ondelete='cascade'` on `log_id`: when the retention cleanup removes a
    log record its object rows go with it, in the same statement. No
    separate retention clock (design D8).
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class CronTaskLogLine(models.Model):
    _name = 'cron.task.log.line'
    _description = 'Scheduled Task Run Log Object'
    _order = 'log_id, id'
    _rec_name = 'display_name'

    log_id = fields.Many2one(
        'cron.task.log', required=True, index=True, ondelete='cascade',
        string='Run Log')
    model = fields.Char(
        required=True, index=True,
        help='Technical model name of the object the run acted on.')
    res_id = fields.Integer(
        required=True, index=True,
        help='Database id of the object the run acted on.')
    role = fields.Selection([
        ('created', 'Created'),
        ('updated', 'Updated'),
        ('deleted', 'Deleted'),
        ('failed', 'Failed'),
        ('external', 'External'),
        ('read', 'Read'),
    ], required=True, default='read', index=True,
        help='What happened to the object:\n'
             'created  — the run produced it\n'
             'updated  — the run changed it in place\n'
             'deleted  — the run removed it\n'
             'failed   — the run could not process it; see detail\n'
             'external — a remote system was touched (kept for consumers '
             'that report it; the engine writes no row for it)\n'
             'read     — the run only looked at it')
    result_model = fields.Char(
        help='Technical model name of what the object became, when the run '
             'produced something.')
    result_id = fields.Integer(
        help='Database id of what the object became.')
    detail = fields.Char(
        help='Free text about this object — typically the error for a '
             'failed row.')

    display_name = fields.Char(compute='_compute_display_name')

    @api.depends('model', 'res_id', 'role', 'result_model', 'result_id')
    def _compute_display_name(self):
        for line in self:
            target = ''
            if line.result_model and line.result_id:
                target = ' → %s,%s' % (line.result_model, line.result_id)
            line.display_name = '%s,%s (%s)%s' % (
                line.model or '?', line.res_id, line.role or '?', target)

    def action_open_target(self):
        """Open the object in its own model's form view.

        Built from `get_formview_action()` so the target model's view and
        access rules apply — not a `Reference` field with a cached selection
        (design D3).

        A row whose object was deleted stays in the list; opening it gives a
        readable message instead of a traceback.
        """
        self.ensure_one()
        if self.model not in self.env:
            raise UserError(_(
                'The model "%s" no longer exists. The object cannot be '
                'opened.') % self.model)
        target = self.env[self.model].browse(self.res_id)
        try:
            if not target.exists():
                raise UserError(_(
                    'The object %(model)s,%(id)s has been deleted. The run '
                    'record is kept — that is what happened.',
                    model=self.model, id=self.res_id))
            target.check_access('read')
            action = target.get_formview_action()
        except UserError:
            raise
        except Exception:  # noqa: BLE001 — a broken link is not a crash
            raise UserError(_(
                'The object %(model)s,%(id)s could not be opened. It may '
                'have been deleted.',
                model=self.model, id=self.res_id)) from None
        action['target'] = 'current'
        return action
