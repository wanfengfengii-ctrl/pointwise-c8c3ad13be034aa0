import json
from dataclasses import dataclass

from air.ledger import find_air_event_by_source
from source.ranges import SourceRange
from source.storage import ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS air_cut_outcomes (
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    cut_id TEXT NOT NULL,
    start INTEGER NOT NULL CHECK (start > 0),
    stop INTEGER NOT NULL CHECK (stop > start),
    played TEXT NOT NULL,
    omitted TEXT NOT NULL,
    PRIMARY KEY (program_id, cut_id)
);
'''


@dataclass(frozen=True)
class CutOutcome:
    program_id: str
    cut_id: str
    interval: SourceRange
    played: tuple[int, ...]
    omitted: tuple[int, ...]


def find_cut_outcome(db, program_id, cut_id):
    row = db.execute(
        'SELECT * FROM air_cut_outcomes WHERE program_id = ? AND cut_id = ?',
        (program_id, cut_id),
    ).fetchone()
    if row is None:
        return None
    return CutOutcome(
        program_id, cut_id, SourceRange(row['start'], row['stop']),
        tuple(json.loads(row['played'])), tuple(json.loads(row['omitted'])),
    )


def read_omitted_sources(db, program_id):
    rows = db.execute('SELECT omitted FROM air_cut_outcomes WHERE program_id = ?', (program_id,))
    return {sequence for row in rows for sequence in json.loads(row['omitted'])}


def apply_air_cut(db, program_id, cut_id, interval):
    existing = find_cut_outcome(db, program_id, cut_id)
    if existing is not None:
        if existing.interval != interval:
            raise ServiceError(409, 'cut_conflict', 'cut already has a different range')
        return existing
    played = []
    omitted = []
    for sequence in range(interval.start, interval.stop):
        if find_air_event_by_source(db, program_id, sequence) is None:
            omitted.append(sequence)
        else:
            played.append(sequence)
    db.execute(
        'INSERT INTO air_cut_outcomes VALUES (?, ?, ?, ?, ?, ?)',
        (program_id, cut_id, interval.start, interval.stop, json.dumps(played), json.dumps(omitted)),
    )
    return CutOutcome(program_id, cut_id, interval, tuple(played), tuple(omitted))


class LocalCutLink:
    def __init__(self, workspace):
        self.workspace = workspace

    def apply(self, program_id, cut_id, interval):
        with self.workspace.transaction(write=True) as db:
            return apply_air_cut(db, program_id, cut_id, interval)

    def lookup(self, program_id, cut_id):
        with self.workspace.transaction() as db:
            return find_cut_outcome(db, program_id, cut_id)
