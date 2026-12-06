from dataclasses import dataclass

from source.ranges import SourceRange
from source.storage import ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS source_frames (
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    source_sequence INTEGER NOT NULL CHECK (source_sequence > 0),
    sample TEXT NOT NULL,
    received_tick INTEGER NOT NULL CHECK (received_tick >= 0),
    PRIMARY KEY (program_id, source_sequence)
);
'''


@dataclass(frozen=True)
class SourceFrame:
    program_id: str
    source_sequence: int
    sample: str
    received_tick: int


def append_source_frame(db, frame):
    db.execute(
        'INSERT INTO source_frames VALUES (?, ?, ?, ?)',
        (frame.program_id, frame.source_sequence, frame.sample, frame.received_tick),
    )
    return frame


def get_source_frame(db, program_id, source_sequence):
    row = db.execute(
        'SELECT * FROM source_frames WHERE program_id = ? AND source_sequence = ?',
        (program_id, source_sequence),
    ).fetchone()
    if row is None:
        raise ServiceError(404, 'missing_frame', 'source frame does not exist')
    return SourceFrame(**dict(row))


def read_source_frames(db, program_id, interval: SourceRange | None = None):
    if interval is None:
        rows = db.execute(
            'SELECT * FROM source_frames WHERE program_id = ? ORDER BY source_sequence',
            (program_id,),
        )
    else:
        rows = db.execute(
            'SELECT * FROM source_frames WHERE program_id = ? '
            'AND source_sequence >= ? AND source_sequence < ? ORDER BY source_sequence',
            (program_id, interval.start, interval.stop),
        )
    return tuple(SourceFrame(**dict(row)) for row in rows)


def next_source_sequence(db, program_id):
    current = db.execute(
        'SELECT COALESCE(MAX(source_sequence), 0) FROM source_frames WHERE program_id = ?',
        (program_id,),
    ).fetchone()[0]
    return current + 1
