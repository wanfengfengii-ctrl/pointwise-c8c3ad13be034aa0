from dataclasses import dataclass

from source.frames import SourceFrame


SCHEMA = '''
CREATE TABLE IF NOT EXISTS air_events (
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    listen_sequence INTEGER NOT NULL CHECK (listen_sequence > 0),
    source_sequence INTEGER NOT NULL,
    delivery_id TEXT NOT NULL UNIQUE REFERENCES deliveries(delivery_id),
    planned_tick INTEGER NOT NULL,
    sample TEXT NOT NULL,
    credit TEXT,
    change_id TEXT,
    PRIMARY KEY (program_id, listen_sequence),
    UNIQUE (program_id, source_sequence),
    FOREIGN KEY (program_id, source_sequence) REFERENCES source_frames(program_id, source_sequence)
);
'''


@dataclass(frozen=True)
class AirEvent:
    program_id: str
    listen_sequence: int
    source_sequence: int
    delivery_id: str
    planned_tick: int
    sample: str
    credit: str | None = None
    change_id: str | None = None


def next_listen_sequence(db, program_id):
    last = db.execute(
        'SELECT COALESCE(MAX(listen_sequence), 0) FROM air_events WHERE program_id = ?',
        (program_id,),
    ).fetchone()[0]
    return last + 1


def append_air_event(db, delivery, frame: SourceFrame, credit=None, change_id=None):
    if frame.program_id != delivery.program_id:
        raise ValueError('source frame belongs to a different program')
    sequence = next_listen_sequence(db, frame.program_id)
    values = (frame.program_id, sequence, frame.source_sequence, delivery.delivery_id,
              delivery.planned_tick, frame.sample, credit, change_id)
    db.execute('INSERT INTO air_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)', values)
    return AirEvent(*values)


def find_air_event_by_source(db, program_id, source_sequence):
    row = db.execute(
        'SELECT * FROM air_events WHERE program_id = ? AND source_sequence = ?',
        (program_id, source_sequence),
    ).fetchone()
    return AirEvent(**dict(row)) if row is not None else None


def get_air_event(db, program_id, listen_sequence):
    row = db.execute(
        'SELECT * FROM air_events WHERE program_id = ? AND listen_sequence = ?',
        (program_id, listen_sequence),
    ).fetchone()
    if row is None:
        raise RuntimeError('committed delivery has no matching air event')
    return AirEvent(**dict(row))


def read_air_events(db, program_id, first=1):
    rows = db.execute(
        'SELECT * FROM air_events WHERE program_id = ? AND listen_sequence >= ? ORDER BY listen_sequence',
        (program_id, first),
    )
    return tuple(AirEvent(**dict(row)) for row in rows)
