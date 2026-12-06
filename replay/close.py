from dataclasses import dataclass

from replay.assemble import assemble_replay
from replay.catalog import store_replay_manifest
from replay.check import check_close_readiness
from source.program import get_program, seal_program, stop_recording
from source.storage import ServiceError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS close_requests (
    program_id TEXT PRIMARY KEY REFERENCES programs(program_id),
    close_id TEXT NOT NULL,
    replay_id TEXT REFERENCES replays(replay_id)
);
'''


@dataclass(frozen=True)
class CloseRequest:
    program_id: str
    close_id: str
    replay_id: str | None

    def payload(self):
        result = {'program_id': self.program_id, 'close_id': self.close_id,
                  'status': 'sealed' if self.replay_id is not None else 'pending'}
        if self.replay_id is not None:
            result['replay_id'] = self.replay_id
        return result


def get_close_request(db, program_id):
    row = db.execute('SELECT * FROM close_requests WHERE program_id = ?', (program_id,)).fetchone()
    return CloseRequest(**dict(row)) if row is not None else None


def close_program(workspace, program_id, close_id):
    identifier(close_id, 'close_id')
    with workspace.transaction(write=True) as db:
        get_program(db, program_id)
        request = get_close_request(db, program_id)
        if request is None:
            db.execute('INSERT INTO close_requests VALUES (?, ?, NULL)', (program_id, close_id))
            stop_recording(db, program_id)
        elif request.close_id != close_id:
            raise ServiceError(409, 'close_conflict', 'program already has a different close request')

    with workspace.transaction(write=True) as db:
        request = get_close_request(db, program_id)
        if request.replay_id is not None:
            return request.payload()
        readiness = check_close_readiness(db, program_id)
        if not readiness.ready:
            return {**request.payload(), 'pending_cuts': readiness.pending_cuts,
                    'pending_deliveries': readiness.pending_deliveries}
        entries = assemble_replay(db, program_id)
        manifest = store_replay_manifest(db, program_id, close_id, entries)
        db.execute('UPDATE close_requests SET replay_id = ? WHERE program_id = ?', (manifest.replay_id, program_id))
        seal_program(db, program_id)
        return CloseRequest(program_id, close_id, manifest.replay_id).payload()
