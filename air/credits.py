"""Durable credit bindings for pilot frames and the desk-facing frame state.

The credit desk owns the credit decision in its own database.  When a
registration or a correction is established it pushes the adopted credit to
the radio through ``POST /credit_bind``; the radio snapshots the binding in
its own database so a pilot frame can still be aired with its last known
credit while the desk is unreachable.  The air event itself copies the
adopted ``credit``/``change_id`` at commit time, so the first delivery
receipt, the live feed and the fixed replay all keep the actual byline.
"""

import json
from dataclasses import dataclass

from source.storage import ServiceError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS frame_credits (
    program_id TEXT NOT NULL REFERENCES programs(program_id),
    source_sequence INTEGER NOT NULL CHECK (source_sequence > 0),
    credit TEXT NOT NULL,
    change_id TEXT,
    PRIMARY KEY (program_id, source_sequence)
);
'''


@dataclass(frozen=True)
class FrameCredit:
    program_id: str
    source_sequence: int
    credit: str
    change_id: str | None


def bind_frame_credit(db, program_id, source_sequence, credit, change_id):
    """Upsert the credit adopted for one registered pilot frame."""
    if not isinstance(credit, str) or not credit:
        raise ServiceError(400, 'invalid_credit', 'credit must be non-empty text')
    if change_id is not None:
        identifier(change_id, 'change_id')
    db.execute(
        'INSERT INTO frame_credits VALUES (?, ?, ?, ?) '
        'ON CONFLICT(program_id, source_sequence) DO UPDATE SET '
        'credit = excluded.credit, change_id = excluded.change_id',
        (program_id, source_sequence, credit, change_id),
    )
    return FrameCredit(program_id, source_sequence, credit, change_id)


def get_frame_credit(db, program_id, source_sequence):
    row = db.execute(
        'SELECT * FROM frame_credits WHERE program_id = ? AND source_sequence = ?',
        (program_id, source_sequence),
    ).fetchone()
    return FrameCredit(**dict(row)) if row is not None else None


def _cut_state(db, program_id, source_sequence):
    """Return the authoritative edit-side cut state covering the frame.

    A pending cut order that covers the frame keeps the correction waiting;
    a formal receipt whose omitted list contains the frame confirms omission.
    """
    rows = db.execute(
        'SELECT o.cut_id, o.start, o.stop, o.status AS order_status, '
        'r.played AS played_json, r.omitted AS omitted_json '
        'FROM cut_orders o LEFT JOIN cut_receipts r '
        '  ON r.program_id = o.program_id AND r.cut_id = o.cut_id '
        'WHERE o.program_id = ? AND o.start <= ? AND ? < o.stop '
        'ORDER BY o.cut_id',
        (program_id, source_sequence, source_sequence),
    ).fetchall()
    pending = None
    for row in rows:
        if row['order_status'] == 'formal' and row['omitted_json'] is not None:
            omitted = tuple(json.loads(row['omitted_json']))
            played = tuple(json.loads(row['played_json']))
            if source_sequence in omitted:
                return {'cut_id': row['cut_id'], 'status': 'formal',
                        'start': row['start'], 'stop': row['stop'],
                        'played': list(played), 'omitted': list(omitted)}
        elif row['order_status'] == 'pending' and pending is None:
            pending = {'cut_id': row['cut_id'], 'status': 'pending',
                       'start': row['start'], 'stop': row['stop']}
    return pending


def _reservation_state(db, program_id, source_sequence):
    row = db.execute(
        'SELECT d.delivery_id, d.planned_tick, d.queued_source, d.status, '
        'CASE WHEN r.delivery_id IS NULL THEN 0 ELSE 1 END AS has_result '
        'FROM deliveries d LEFT JOIN delivery_results r '
        '  ON r.delivery_id = d.delivery_id '
        'WHERE d.program_id = ? AND d.queued_source = ? '
        'ORDER BY d.planned_tick ASC, d.rowid ASC LIMIT 1',
        (program_id, source_sequence),
    ).fetchone()
    if row is None:
        return None
    return {'delivery_id': row['delivery_id'], 'planned_tick': row['planned_tick'],
            'queued_source': row['queued_source'], 'delivery_status': row['status'],
            'has_result': bool(row['has_result'])}


def frame_credit_state(db, program_id, source_sequence):
    """Aggregate everything the credit desk needs to decide a correction."""
    frame = db.execute(
        'SELECT source_sequence FROM source_frames '
        'WHERE program_id = ? AND source_sequence = ?',
        (program_id, source_sequence),
    ).fetchone()
    if frame is None:
        return None
    aired_row = db.execute(
        'SELECT delivery_id, listen_sequence, planned_tick, credit, change_id '
        'FROM air_events WHERE program_id = ? AND source_sequence = ?',
        (program_id, source_sequence),
    ).fetchone()
    credit = get_frame_credit(db, program_id, source_sequence)
    cut = _cut_state(db, program_id, source_sequence)
    return {
        'program_id': program_id,
        'source_sequence': source_sequence,
        'exists': True,
        'aired': None if aired_row is None else {
            'delivery_id': aired_row['delivery_id'],
            'listen_sequence': aired_row['listen_sequence'],
            'planned_tick': aired_row['planned_tick'],
            'credit': aired_row['credit'],
            'change_id': aired_row['change_id'],
        },
        # Only a signed/formal cut receipt confirms omission; a durably
        # applied but unverified outcome still leaves the cut pending.
        'omitted': cut is not None and cut['status'] == 'formal',
        'cut': cut,
        'reservation': _reservation_state(db, program_id, source_sequence),
        'credit': None if credit is None else {
            'credit': credit.credit, 'change_id': credit.change_id},
    }
