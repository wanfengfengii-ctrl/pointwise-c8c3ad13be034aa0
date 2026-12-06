from dataclasses import dataclass

from buffer.clock import advance_program_tick, read_program_tick
from buffer.readiness import assess_readiness
from source.storage import ServiceError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id TEXT PRIMARY KEY,
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    planned_tick INTEGER NOT NULL CHECK (planned_tick >= 0),
    queued_source INTEGER,
    status TEXT NOT NULL CHECK (status IN ('pending', 'played', 'empty')),
    FOREIGN KEY (program_id, queued_source) REFERENCES source_frames(program_id, source_sequence)
);
CREATE INDEX IF NOT EXISTS deliveries_pending ON deliveries(program_id, status, planned_tick);
'''


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    program_id: str
    planned_tick: int
    queued_source: int | None
    status: str


def get_delivery(db, program_id, delivery_id):
    identifier(delivery_id, 'delivery_id')
    row = db.execute('SELECT * FROM deliveries WHERE delivery_id = ?', (delivery_id,)).fetchone()
    if row is None:
        return None
    delivery = Delivery(**dict(row))
    if delivery.program_id != program_id:
        raise ServiceError(409, 'delivery_conflict', 'delivery belongs to a different program')
    return delivery


def reserve_delivery(db, program, delivery_id, aired, omitted):
    existing = get_delivery(db, program.program_id, delivery_id)
    if existing is not None:
        return existing
    candidate = None
    if program.state == 'sealed':
        tick = read_program_tick(db, program.program_id)
    else:
        tick = advance_program_tick(db, program.program_id)
        readiness = assess_readiness(db, program, tick, aired, omitted)
        if readiness.candidate is not None:
            candidate = readiness.candidate.source_sequence
    db.execute(
        "INSERT INTO deliveries VALUES (?, ?, ?, ?, 'pending')",
        (delivery_id, program.program_id, tick, candidate),
    )
    return Delivery(delivery_id, program.program_id, tick, candidate, 'pending')


def list_unsettled_deliveries(db, program_id):
    rows = db.execute(
        "SELECT * FROM deliveries WHERE program_id = ? AND status = 'pending' ORDER BY planned_tick, delivery_id",
        (program_id,),
    )
    return tuple(Delivery(**dict(row)) for row in rows)


def settle_delivery(db, delivery, status):
    if status not in ('played', 'empty'):
        raise ValueError('delivery settlement requires a committed result')
    current = get_delivery(db, delivery.program_id, delivery.delivery_id)
    if current is None or current.status not in ('pending', status):
        raise RuntimeError('delivery settlement conflicts with the queue')
    if current.status == 'pending':
        db.execute('UPDATE deliveries SET status = ? WHERE delivery_id = ?', (status, delivery.delivery_id))
