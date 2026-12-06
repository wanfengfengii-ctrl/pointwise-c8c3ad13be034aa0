from source.storage import MAX_INTEGER, ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS program_clocks (
    program_id TEXT PRIMARY KEY REFERENCES programs(program_id),
    tick INTEGER NOT NULL CHECK (tick >= 0)
);
'''


def read_program_tick(db, program_id):
    row = db.execute('SELECT tick FROM program_clocks WHERE program_id = ?', (program_id,)).fetchone()
    return row['tick'] if row is not None else 0


def advance_program_tick(db, program_id):
    current = read_program_tick(db, program_id)
    if current == MAX_INTEGER:
        raise ServiceError(409, 'clock_exhausted', 'program clock cannot be advanced')
    tick = current + 1
    db.execute(
        'INSERT INTO program_clocks VALUES (?, ?) ON CONFLICT(program_id) DO UPDATE SET tick = excluded.tick',
        (program_id, tick),
    )
    return tick
