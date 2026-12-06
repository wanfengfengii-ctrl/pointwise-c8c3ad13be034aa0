"""Credit desk business rules: one registration per program, one correction.

The desk owns its own SQLite database and reaches the radio over HTTP.  The
decision rules implement the task's availability protocol:

* registration and correction are durable identities keyed by program /
  change id; identical parameters resume the original outcome;
* a correction is rejected with the original ``/tick`` receipt once the
  registered frame has actually spoken (even if that first delivery reply
  was lost);
* confirmed omission rejects the correction with ``receipt: null``;
* while the radio cannot be verified, a correction is established locally
  only when the desk's last durable state proves the frame's broadcast
  qualification was never claimed and no cut is pending; otherwise the
  request stays pending (202) and resumes with the same parameters.
"""

import json
import threading
import unicodedata

from desk.radio_link import HttpRadioLink, RadioUnavailable, resolve_radio_url
from desk.storage import DeskWorkspace
from source.storage import ServiceError, identifier, integer


def validate_credit(value):
    if not isinstance(value, str):
        raise ServiceError(400, 'invalid_credit', 'credit must be a UTF-8 string')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as error:
        raise ServiceError(400, 'invalid_credit', 'credit must be UTF-8 text') from error
    if not any(not ch.isspace() and not unicodedata.category(ch).startswith('C')
               for ch in value):
        raise ServiceError(400, 'invalid_credit', 'credit must contain visible text')
    return value


def registration_payload(row):
    return {'program_id': row['program_id'], 'source_sequence': row['source_sequence'],
            'credit': row['credit']}


def changed_payload(row):
    return {'status': 'changed', 'program_id': row['program_id'],
            'source_sequence': row['source_sequence'], 'change_id': row['change_id'],
            'credit': row['credit']}


def pending_change_payload(row):
    return {'status': 'pending', 'program_id': row['program_id'],
            'change_id': row['change_id']}


def conflict_payload(row, reason, receipt):
    return {'status': 'conflict', 'program_id': row['program_id'],
            'change_id': row['change_id'], 'reason': reason, 'receipt': receipt}


class DeskAPI:
    def __init__(self, directory=None, *, workspace=None, radio_link=None):
        self.workspace = workspace or DeskWorkspace(directory).initialize()
        self.radio = radio_link or HttpRadioLink(resolve_radio_url(self.workspace.directory))
        self._stop = threading.Event()
        self._reconciler = None

    # ------------------------------------------------------------------ rows

    def _registration(self, db, program_id):
        return db.execute('SELECT * FROM credit_registrations WHERE program_id = ?',
                          (program_id,)).fetchone()

    def _change(self, db, program_id, change_id):
        return db.execute('SELECT * FROM credit_changes WHERE program_id = ? AND change_id = ?',
                          (program_id, change_id)).fetchone()

    def _has_changed_change(self, program_id):
        with self.workspace.transaction() as db:
            row = db.execute(
                "SELECT 1 FROM credit_changes WHERE program_id = ? AND status = 'changed' LIMIT 1",
                (program_id,)).fetchone()
        return row is not None

    # ----------------------------------------------------------- registration

    def register_credit(self, program_id, source_sequence, credit):
        identifier(program_id, 'program_id')
        integer(source_sequence, 'source_sequence', minimum=1)
        validate_credit(credit)
        with self.workspace.transaction(write=True) as db:
            row = self._registration(db, program_id)
            if row is not None:
                if row['source_sequence'] != source_sequence or row['credit'] != credit:
                    raise ServiceError(
                        409, 'credit_registration_conflict',
                        'program already registered with another frame or initial credit')
                reg = dict(row)
            else:
                db.execute(
                    'INSERT INTO credit_registrations '
                    '(program_id, source_sequence, credit, status, bind_synced) '
                    "VALUES (?, ?, ?, 'pending', 0)",
                    (program_id, source_sequence, credit))
                reg = dict(self._registration(db, program_id))
        if reg['status'] == 'active' and reg['bind_synced'] == 1:
            return 200, registration_payload(reg)
        return self._verify_registration(reg)

    def _discard_pending_registration(self, reg):
        """Remove a row that was only kept for an inconclusive query.

        A definitive 404/409 from the radio means the registration request is
        rejected; the program identity must not be held by an unverified
        frame attempt.  Rows born from a transport failure stay pending so
        same-parameter resumption can continue.
        """
        if reg.get('status') != 'pending':
            return
        with self.workspace.transaction(write=True) as db:
            db.execute(
                "DELETE FROM credit_registrations WHERE program_id = ? AND status = 'pending'",
                (reg['program_id'],))

    def _verify_registration(self, reg):
        try:
            status, state = self.radio.frame_state(reg['program_id'], reg['source_sequence'])
        except RadioUnavailable:
            return 202, {'status': 'pending', 'program_id': reg['program_id'],
                          'source_sequence': reg['source_sequence'], 'credit': reg['credit']}
        if status == 404:
            self._discard_pending_registration(reg)
            code = state.get('error') if isinstance(state, dict) else None
            raise ServiceError(404, code if code in ('unknown_program', 'missing_frame')
                               else 'unknown_reference',
                               'radio does not know the program or registered frame')
        if status != 200 or not isinstance(state, dict) or not state.get('exists'):
            return 202, {'status': 'pending', 'program_id': reg['program_id'],
                         'source_sequence': reg['source_sequence'], 'credit': reg['credit']}
        if state.get('aired'):
            self._discard_pending_registration(reg)
            raise ServiceError(409, 'frame_already_played',
                                'registered frame has already been broadcast')
        if state.get('omitted'):
            self._discard_pending_registration(reg)
            raise ServiceError(409, 'frame_omitted',
                                'registered frame has been confirmed omitted')
        cut = state.get('cut') or {}
        reservation = state.get('reservation') or {}
        with self.workspace.transaction(write=True) as db:
            db.execute(
                "UPDATE credit_registrations SET status = 'active', "
                'qualification_delivery = ?, qualification_tick = ?, cut_pending_id = ?, '
                "updated_at = datetime('now') WHERE program_id = ?",
                (reservation.get('delivery_id'), reservation.get('planned_tick'),
                 cut.get('cut_id') if cut.get('status') == 'pending' else None,
                 reg['program_id']))
            reg = dict(self._registration(db, reg['program_id']))
        self._ensure_initial_binding(reg)
        reg = self._fresh_registration(reg['program_id'])
        return 200, registration_payload(reg)

    def _fresh_registration(self, program_id):
        with self.workspace.transaction() as db:
            return dict(self._registration(db, program_id))

    def _ensure_initial_binding(self, reg):
        if reg['bind_synced'] == 1:
            return
        if self._has_changed_change(reg['program_id']):
            # A correction binding already owns the radio credit for the frame.
            with self.workspace.transaction(write=True) as db:
                db.execute("UPDATE credit_registrations SET bind_synced = 1 WHERE program_id = ?",
                           (reg['program_id'],))
            return
        try:
            status, _ = self.radio.bind_credit(
                reg['program_id'], reg['source_sequence'], reg['credit'], None)
        except RadioUnavailable:
            return
        if status == 200:
            with self.workspace.transaction(write=True) as db:
                db.execute("UPDATE credit_registrations SET bind_synced = 1 WHERE program_id = ?",
                           (reg['program_id'],))

    # ------------------------------------------------------------ correction

    def submit_change(self, program_id, change_id, credit):
        identifier(program_id, 'program_id')
        identifier(change_id, 'change_id')
        validate_credit(credit)
        with self.workspace.transaction() as db:
            reg_row = self._registration(db, program_id)
            if reg_row is None:
                raise ServiceError(404, 'unknown_credit_registration',
                                   'program has no credit registration')
            reg = dict(reg_row)
            ch_row = self._change(db, program_id, change_id)
            other = db.execute(
                'SELECT change_id FROM credit_changes WHERE program_id = ? AND change_id <> ? '
                'LIMIT 1', (program_id, change_id)).fetchone()
        if other is not None:
            raise ServiceError(409, 'change_conflict',
                                'each program accepts only one credit change')
        if ch_row is not None:
            ch = dict(ch_row)
            if ch['credit'] != credit:
                raise ServiceError(409, 'change_conflict',
                                   'change id was already used with different parameters')
            return self._resume_change(reg, ch)
        with self.workspace.transaction(write=True) as db:
            db.execute(
                'INSERT INTO credit_changes '
                '(program_id, change_id, credit, source_sequence, status, sync_state) '
                "VALUES (?, ?, ?, ?, 'pending', 'none')",
                (program_id, change_id, credit, reg['source_sequence']))
            ch = dict(self._change(db, program_id, change_id))
        return self._resolve_change(reg, ch)

    def _resume_change(self, reg, ch):
        if ch['status'] == 'changed':
            self._sync_changed_binding(ch)
            ch = self._fresh_change(ch['program_id'], ch['change_id'])
            return 200, changed_payload(ch)
        if ch['status'] == 'rejected_played':
            receipt = json.loads(ch['receipt']) if ch['receipt'] else None
            return 409, conflict_payload(ch, 'already_played', receipt)
        if ch['status'] == 'rejected_omitted':
            return 409, conflict_payload(ch, 'omitted', None)
        reg = self._fresh_registration(reg['program_id'])
        return self._resolve_change(reg, ch)

    def _fresh_change(self, program_id, change_id):
        with self.workspace.transaction() as db:
            return dict(self._change(db, program_id, change_id))

    def _resolve_change(self, reg, ch):
        try:
            status, state = self.radio.frame_state(
                reg['program_id'], reg['source_sequence'])
        except RadioUnavailable:
            return self._offline_decision(reg, ch)
        if status == 404:
            code = state.get('error') if isinstance(state, dict) else None
            raise ServiceError(404, code if code in ('unknown_program', 'missing_frame')
                               else 'unknown_reference',
                               'radio reference is unknown')
        if status != 200 or not isinstance(state, dict) or not state.get('exists'):
            return 202, pending_change_payload(ch)

        self._cache_snapshot(reg, state)
        reg = self._fresh_registration(reg['program_id'])

        if state.get('aired'):
            return self._reject_played(ch, state['aired'].get('delivery_id'))
        if state.get('omitted'):
            self._store_terminal(ch, 'rejected_omitted', None)
            ch = self._fresh_change(ch['program_id'], ch['change_id'])
            return 409, conflict_payload(ch, 'omitted', None)
        cut = state.get('cut') or {}
        if cut.get('status') == 'pending':
            return 202, pending_change_payload(ch)
        return self._establish_changed(reg, ch)

    def _cache_snapshot(self, reg, state):
        reservation = state.get('reservation') or {}
        cut = state.get('cut') or {}
        with self.workspace.transaction(write=True) as db:
            db.execute(
                "UPDATE credit_registrations SET "
                'qualification_delivery = COALESCE(?, qualification_delivery), '
                'qualification_tick = COALESCE(?, qualification_tick), '
                "cut_pending_id = ?, updated_at = datetime('now') WHERE program_id = ?",
                (reservation.get('delivery_id'), reservation.get('planned_tick'),
                 cut.get('cut_id') if cut.get('status') == 'pending' else None,
                 reg['program_id']))

    def _refresh_snapshot(self, reg):
        """Keep the cached qualification/cut facts fresh for offline decisions."""
        try:
            status, state = self.radio.frame_state(
                reg['program_id'], reg['source_sequence'])
        except RadioUnavailable:
            return
        if status == 200 and isinstance(state, dict) and state.get('exists'):
            self._cache_snapshot(reg, state)

    def _offline_decision(self, reg, ch):
        # The offline fast path is only safe when the desk's last verified
        # snapshot proves no delivery claimed the frame and no cut outcome is
        # still being checked.  Anything less stays pending for same-param
        # resumption once contact returns.
        if (reg['status'] == 'active' and not reg['qualification_delivery']
                and not reg['cut_pending_id']):
            return self._establish_changed(reg, ch)
        return 202, pending_change_payload(ch)

    def _reject_played(self, ch, delivery_id):
        if not delivery_id:
            return 202, pending_change_payload(ch)
        try:
            status, receipt = self.radio.tick_receipt(ch['program_id'], delivery_id)
        except RadioUnavailable:
            return 202, pending_change_payload(ch)
        if status != 200 or not isinstance(receipt, dict) or receipt.get('status') != 'played':
            return 202, pending_change_payload(ch)
        self._store_terminal(ch, 'rejected_played',
                             json.dumps(receipt, ensure_ascii=False))
        ch = self._fresh_change(ch['program_id'], ch['change_id'])
        return 409, conflict_payload(ch, 'already_played', receipt)

    def _store_terminal(self, ch, terminal_status, receipt_text):
        with self.workspace.transaction(write=True) as db:
            db.execute(
                "UPDATE credit_changes SET status = ?, receipt = ?, "
                "updated_at = datetime('now') WHERE program_id = ? AND change_id = ? "
                "AND status = 'pending'",
                (terminal_status, receipt_text, ch['program_id'], ch['change_id']))

    def _establish_changed(self, reg, ch):
        with self.workspace.transaction(write=True) as db:
            db.execute(
                "UPDATE credit_changes SET status = 'changed', sync_state = 'pending', "
                "updated_at = datetime('now') WHERE program_id = ? AND change_id = ? "
                "AND status = 'pending'",
                (ch['program_id'], ch['change_id']))
        ch = self._fresh_change(ch['program_id'], ch['change_id'])
        self._sync_changed_binding(ch)
        ch = self._fresh_change(ch['program_id'], ch['change_id'])
        return 200, changed_payload(ch)

    def _sync_changed_binding(self, ch):
        try:
            status, _ = self.radio.bind_credit(
                ch['program_id'], ch['source_sequence'], ch['credit'], ch['change_id'])
        except RadioUnavailable:
            return
        if status == 200:
            with self.workspace.transaction(write=True) as db:
                db.execute(
                    "UPDATE credit_changes SET sync_state = 'synced', "
                    "updated_at = datetime('now') WHERE program_id = ? AND change_id = ?",
                    (ch['program_id'], ch['change_id']))

    # ------------------------------------------------- radio -> desk callback

    def receive_qualification(self, program_id, source_sequence, delivery_id, planned_tick):
        program_id = identifier(program_id, 'program_id')
        source_sequence = integer(source_sequence, 'source_sequence', minimum=1)
        delivery_id = identifier(delivery_id, 'delivery_id')
        planned_tick = integer(planned_tick, 'planned_tick', minimum=0)
        with self.workspace.transaction(write=True) as db:
            reg = self._registration(db, program_id)
            if reg is None or reg['source_sequence'] != source_sequence:
                return 200, {'status': 'ok', 'applied': False}
            db.execute(
                "UPDATE credit_registrations SET qualification_delivery = ?, "
                "qualification_tick = ?, updated_at = datetime('now') WHERE program_id = ?",
                (delivery_id, planned_tick, program_id))
        return 200, {'status': 'ok', 'applied': True}

    # ----------------------------------------------------------- reconciler

    def reconcile_once(self):
        try:
            with self.workspace.transaction() as db:
                pending_regs = [dict(row) for row in db.execute(
                    "SELECT * FROM credit_registrations WHERE status = 'pending'")]
                active_regs = [dict(row) for row in db.execute(
                    "SELECT * FROM credit_registrations WHERE status = 'active'")]
                pending_changes = [dict(row) for row in db.execute(
                    "SELECT * FROM credit_changes WHERE status = 'pending'")]
                unsynced_changes = [dict(row) for row in db.execute(
                    "SELECT * FROM credit_changes WHERE status = 'changed' "
                    "AND sync_state <> 'synced'")]
                unsynced_regs = [dict(row) for row in db.execute(
                    "SELECT * FROM credit_registrations WHERE status = 'active' "
                    "AND bind_synced = 0")]
            for reg in pending_regs:
                try:
                    self._verify_registration(reg)
                except Exception:
                    pass
            for reg in active_regs:
                try:
                    self._refresh_snapshot(reg)
                except Exception:
                    pass
            for ch in pending_changes:
                try:
                    reg = self._fresh_registration(ch['program_id'])
                    self._resolve_change(reg, ch)
                except Exception:
                    pass
            for ch in unsynced_changes:
                try:
                    self._sync_changed_binding(ch)
                except Exception:
                    pass
            for reg in unsynced_regs:
                try:
                    self._ensure_initial_binding(reg)
                except Exception:
                    pass
        except Exception:
            pass

    def start_reconciler(self, interval=0.25):
        if self._reconciler is not None:
            return
        self._stop.clear()

        def loop():
            while not self._stop.wait(interval):
                self.reconcile_once()

        self._reconciler = threading.Thread(target=loop, name='credit-desk-reconciler',
                                           daemon=True)
        self._reconciler.start()

    def stop_reconciler(self):
        self._stop.set()
        thread = self._reconciler
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._reconciler = None
