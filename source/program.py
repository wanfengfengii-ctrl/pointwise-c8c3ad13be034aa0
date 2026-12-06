from dataclasses import dataclass

from source.storage import ServiceError, identifier, integer


SCHEMA = '''
CREATE TABLE IF NOT EXISTS programs (
    program_id TEXT PRIMARY KEY,
    delay INTEGER NOT NULL CHECK (delay >= 0),
    state TEXT NOT NULL CHECK (state IN ('recording', 'closing', 'sealed'))
);
'''


@dataclass(frozen=True)
class Program:
    program_id: str
    delay: int
    state: str


def get_program(db, program_id):
    row = db.execute('SELECT * FROM programs WHERE program_id = ?', (program_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_program', 'program does not exist')
    return Program(**dict(row))


def open_program(db, program_id, delay):
    identifier(program_id, 'program_id')
    integer(delay, 'delay')
    db.execute(
        "INSERT INTO programs VALUES (?, ?, 'recording') ON CONFLICT(program_id) DO NOTHING",
        (program_id, delay),
    )
    program = get_program(db, program_id)
    if program.delay != delay:
        raise ServiceError(409, 'program_conflict', 'program already has a different delay')
    return program


def stop_recording(db, program_id):
    db.execute(
        "UPDATE programs SET state = 'closing' WHERE program_id = ? AND state = 'recording'",
        (program_id,),
    )


def seal_program(db, program_id):
    updated = db.execute(
        "UPDATE programs SET state = 'sealed' WHERE program_id = ? AND state = 'closing'",
        (program_id,),
    )
    if updated.rowcount != 1:
        raise RuntimeError('only a closing program can be sealed')
