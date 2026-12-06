from dataclasses import dataclass

from air.ledger import AirEvent, get_air_event
from source.storage import ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS delivery_results (
    delivery_id TEXT PRIMARY KEY REFERENCES deliveries(delivery_id),
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    listen_sequence INTEGER,
    next_due_tick TEXT,
    CHECK (listen_sequence IS NULL OR next_due_tick IS NULL),
    FOREIGN KEY (program_id, listen_sequence) REFERENCES air_events(program_id, listen_sequence)
);
'''


@dataclass(frozen=True)
class AirReceipt:
    status: str
    program_id: str
    delivery_id: str
    tick: int
    event: AirEvent | None
    next_due_tick: int | None


def record_delivery_result(db, delivery, event, next_due_tick=None):
    listen_sequence = None
    if event is not None:
        if event.delivery_id != delivery.delivery_id or event.program_id != delivery.program_id:
            raise ValueError('air event does not match the delivery identity')
        listen_sequence = event.listen_sequence
        next_due_tick = None
    db.execute(
        'INSERT INTO delivery_results VALUES (?, ?, ?, ?)',
        (delivery.delivery_id, delivery.program_id, listen_sequence,
         str(next_due_tick) if next_due_tick is not None else None),
    )
    return AirReceipt('played' if event is not None else 'empty', delivery.program_id,
                      delivery.delivery_id, delivery.planned_tick, event, next_due_tick)


def find_delivery_result(db, delivery):
    row = db.execute(
        'SELECT * FROM delivery_results WHERE delivery_id = ?', (delivery.delivery_id,),
    ).fetchone()
    if row is None:
        return None
    if row['program_id'] != delivery.program_id:
        raise RuntimeError('committed result belongs to a different program')
    event = None
    if row['listen_sequence'] is not None:
        event = get_air_event(db, delivery.program_id, row['listen_sequence'])
        if event.delivery_id != delivery.delivery_id:
            raise RuntimeError('committed result refers to a different air event')
    next_due = int(row['next_due_tick']) if row['next_due_tick'] is not None else None
    return AirReceipt('played' if event is not None else 'empty', delivery.program_id,
                      delivery.delivery_id, delivery.planned_tick, event, next_due)


def get_air_receipt(db, delivery):
    receipt = find_delivery_result(db, delivery)
    if receipt is None:
        raise ServiceError(404, 'missing_delivery_result', 'delivery has no committed result')
    return receipt
