# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Monthly local accounting. Only aggregate counts and costs are persisted."""
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_CEILING


class BudgetExceeded(Exception):
    pass


def cost_micro_usd(inputs, outputs, settings):
    # USD per million tokens is equivalent to micro-USD per token.
    amount = inputs * Decimal(str(settings['input_price'])) + outputs * Decimal(str(settings['output_price']))
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


class UsageLedger:
    def __init__(self, path, today=date.today):
        self.path = path
        self.today = today

    def month(self):
        return self.today().strftime('%Y-%m')

    def reserve(self, inputs, outputs, settings):
        month = self.month()
        estimate = cost_micro_usd(inputs, outputs, settings)
        limit = Decimal(str(settings['monthly_budget'])) * 1_000_000
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                month TEXT PRIMARY KEY, inputs INTEGER DEFAULT 0, outputs INTEGER DEFAULT 0,
                spent INTEGER DEFAULT 0, reserved INTEGER DEFAULT 0, outstanding INTEGER DEFAULT 0,
                unpriced INTEGER DEFAULT 0)""")
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO usage(month) VALUES (?)', (month,))
            used, = db.execute('SELECT spent+reserved FROM usage WHERE month=?', (month,)).fetchone()
            if limit and used + estimate > limit:
                raise BudgetExceeded
            db.execute('UPDATE usage SET reserved=reserved+?, outstanding=outstanding+1 WHERE month=?',
                       (estimate, month))
        return month, estimate

    def settle(self, reservation, usage, settings):
        if not isinstance(usage, dict):
            return
        inputs, outputs = usage.get('input_tokens'), usage.get('output_tokens')
        if any(type(n) is not int or not 0 <= n <= 1_000_000_000 for n in (inputs, outputs)):
            return
        month, estimate = reservation
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("""UPDATE usage SET inputs=inputs+?, outputs=outputs+?, spent=spent+?,
                          reserved=reserved-?, outstanding=outstanding-1, unpriced=unpriced+? WHERE month=?""",
                       (inputs, outputs, cost_micro_usd(inputs, outputs, settings), estimate,
                        (0 if settings['input_price'] else inputs) + (0 if settings['output_price'] else outputs), month))

    def summary(self, budget):
        month = self.month()
        row = None
        if self.path.is_file():
            with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute('SELECT inputs,outputs,spent,reserved,outstanding,unpriced FROM usage WHERE month=?',
                                 (month,)).fetchone()
        inputs, outputs, spent, reserved, outstanding, unpriced = row or (0, 0, 0, 0, 0, 0)
        return {'month': month, 'inputs': inputs, 'outputs': outputs, 'spent': spent / 1_000_000,
                'reserved': reserved / 1_000_000, 'outstanding': outstanding, 'unpriced': unpriced, 'budget': budget}
