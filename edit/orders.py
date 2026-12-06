from dataclasses import dataclass

from source.ranges import SourceRange
from source.storage import ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS cut_orders (
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    cut_id TEXT NOT NULL,
    start INTEGER NOT NULL CHECK (start > 0),
    stop INTEGER NOT NULL CHECK (stop > start),
    status TEXT NOT NULL CHECK (status IN ('pending', 'formal')),
    PRIMARY KEY (program_id, cut_id)
);
'''


@dataclass(frozen=True)
class CutOrder:
    program_id: str
    cut_id: str
    interval: SourceRange
    status: str

    def match(self, interval):
        if self.interval != interval:
            raise ServiceError(409, 'cut_conflict', 'cut already has a different range')
        return self


def _from_row(row):
    return CutOrder(row['program_id'], row['cut_id'], SourceRange(row['start'], row['stop']), row['status'])


def find_cut_order(db, program_id, cut_id):
    row = db.execute(
        'SELECT * FROM cut_orders WHERE program_id = ? AND cut_id = ?', (program_id, cut_id),
    ).fetchone()
    return _from_row(row) if row is not None else None


def get_cut_order(db, program_id, cut_id):
    order = find_cut_order(db, program_id, cut_id)
    if order is None:
        raise ServiceError(404, 'unknown_cut', 'cut order does not exist')
    return order


def register_cut_order(db, cut_id, selection):
    program_id, interval = selection.program_id, selection.interval
    existing = find_cut_order(db, program_id, cut_id)
    if existing is not None:
        return existing.match(interval)
    db.execute(
        "INSERT INTO cut_orders VALUES (?, ?, ?, ?, 'pending')",
        (program_id, cut_id, interval.start, interval.stop),
    )
    return CutOrder(program_id, cut_id, interval, 'pending')


def list_pending_cut_orders(db, program_id):
    rows = db.execute(
        "SELECT * FROM cut_orders WHERE program_id = ? AND status = 'pending' ORDER BY cut_id",
        (program_id,),
    )
    return tuple(_from_row(row) for row in rows)
