import json
from dataclasses import asdict, dataclass

from replay.assemble import ReplayEntry
from source.storage import ServiceError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS replays (
    replay_id TEXT PRIMARY KEY,
    program_id TEXT NOT NULL UNIQUE REFERENCES programs(program_id),
    entries TEXT NOT NULL
);
'''


@dataclass(frozen=True)
class ReplayManifest:
    replay_id: str
    program_id: str
    entries: tuple[ReplayEntry, ...]


def store_replay_manifest(db, program_id, close_id, entries):
    replay_id = f'{program_id}.{close_id}'
    db.execute(
        'INSERT INTO replays VALUES (?, ?, ?)',
        (replay_id, program_id, json.dumps([asdict(entry) for entry in entries], ensure_ascii=False)),
    )
    return ReplayManifest(replay_id, program_id, entries)


def get_replay(db, replay_id):
    row = db.execute('SELECT * FROM replays WHERE replay_id = ?', (replay_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_replay', 'replay does not exist')
    entries = tuple(ReplayEntry(**fields) for fields in json.loads(row['entries']))
    return ReplayManifest(row['replay_id'], row['program_id'], entries)
