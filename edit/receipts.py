import json
from dataclasses import dataclass

from edit.orders import CutOrder, get_cut_order


SCHEMA = '''
CREATE TABLE IF NOT EXISTS cut_receipts (
    program_id TEXT NOT NULL,
    cut_id TEXT NOT NULL,
    played TEXT NOT NULL,
    omitted TEXT NOT NULL,
    PRIMARY KEY (program_id, cut_id),
    FOREIGN KEY (program_id, cut_id) REFERENCES cut_orders(program_id, cut_id)
);
'''


@dataclass(frozen=True)
class CutReceipt:
    order: CutOrder
    played: tuple[int, ...] | None = None
    omitted: tuple[int, ...] | None = None

    def payload(self):
        result = {
            'program_id': self.order.program_id, 'cut_id': self.order.cut_id,
            'start': self.order.interval.start, 'stop': self.order.interval.stop,
            'status': self.order.status,
        }
        if self.order.status == 'formal':
            result.update(played=self.played, omitted=self.omitted)
        return result


def get_cut_receipt(db, program_id, cut_id):
    order = get_cut_order(db, program_id, cut_id)
    if order.status == 'pending':
        return CutReceipt(order)
    row = db.execute(
        'SELECT played, omitted FROM cut_receipts WHERE program_id = ? AND cut_id = ?',
        (program_id, cut_id),
    ).fetchone()
    if row is None:
        raise RuntimeError('formal cut has no signed receipt')
    return CutReceipt(order, tuple(json.loads(row['played'])), tuple(json.loads(row['omitted'])))


def _matches_order(order, outcome):
    if (order.program_id, order.cut_id, order.interval) != (outcome.program_id, outcome.cut_id, outcome.interval):
        return False
    all_frames = outcome.played + outcome.omitted
    if any(type(seq) is not int or not order.interval.contains(seq) for seq in all_frames):
        return False
    if len(all_frames) != order.interval.length() or len(set(all_frames)) != len(all_frames):
        return False
    return (outcome.played == tuple(sorted(outcome.played))
            and outcome.omitted == tuple(sorted(outcome.omitted)))


def store_cut_receipt(db, program_id, cut_id, outcome):
    current = get_cut_receipt(db, program_id, cut_id)
    if current.order.status == 'formal' or not _matches_order(current.order, outcome):
        return current
    db.execute(
        'INSERT INTO cut_receipts VALUES (?, ?, ?, ?)',
        (program_id, cut_id, json.dumps(outcome.played), json.dumps(outcome.omitted)),
    )
    db.execute(
        "UPDATE cut_orders SET status = 'formal' WHERE program_id = ? AND cut_id = ?",
        (program_id, cut_id),
    )
    return get_cut_receipt(db, program_id, cut_id)
