"""End-to-end tests for the independent credit desk and credit-aware radio.

These tests drive the real loopback HTTP services (radio + desk, each with
its own SQLite database), the radio_lab fault relay, and the durable
reservation helpers, covering the four CREDITS.md scenarios plus the
status/validation contract and restart recovery.
"""

import json
import time
import threading
import unittest
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from air.advance import reserve_air
from desk.service import create_desk_server
from desk.radio_link import HttpRadioLink
from radio_lab import relay, require_drop
from source.service import create_server
from tests.support import InterruptedCutLink, Workspace


def call(port, method, path, payload=None, query=None, raw_body=None):
    connection = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        if query:
            path = path + '?' + urlencode(query)
        body = None
        headers = {}
        if raw_body is not None:
            body = raw_body
            headers['Content-Type'] = 'application/json'
        elif payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        try:
            parsed = json.loads(data.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            parsed = data
        return response.status, parsed
    finally:
        connection.close()


class Faults:
    def __init__(self):
        self.block = False
        self.drop_tick_reply = False
        self.captured = []


class CreditWorld:
    def __init__(self, directory, *, cut_link=None, reconcile_desk=False):
        self.directory = directory
        self.radio_dir = f'{directory}/radio'
        self.desk_dir = f'{directory}/desk'
        self.cut_link = cut_link
        self.reconcile_desk = reconcile_desk
        self.radio_server = None
        self.desk_server = None
        self.radio_thread = None
        self.desk_thread = None
        self.start_radio()
        self.start_desk()
        self.radio_api.workspace.desk_base_url = f'http://127.0.0.1:{self.desk_port}'

    @property
    def radio_port(self):
        return self.radio_server.server_port

    @property
    def desk_port(self):
        return self.desk_server.server_port

    @property
    def radio_api(self):
        return self.radio_server.api

    def start_radio(self):
        self.radio_server = create_server(self.radio_dir, 0, cut_link=self.cut_link)
        self.radio_thread = _serve_in_thread(self.radio_server)

    def stop_radio(self):
        if self.radio_server is not None:
            self._radio_port_saved = self.radio_server.server_port
            self.radio_server.shutdown()
            self.radio_thread.join(timeout=5)
            self.radio_server.server_close()
        self.radio_server = None
        self.radio_thread = None

    def restart_radio(self):
        port = getattr(self, '_radio_port_saved', None) or self.radio_port
        self.stop_radio()
        self.radio_server = create_server(self.radio_dir, port, cut_link=self.cut_link)
        self.radio_thread = _serve_in_thread(self.radio_server)
        self.radio_api.workspace.desk_base_url = f'http://127.0.0.1:{self.desk_port}'

    def start_desk(self, radio_url=None):
        link = HttpRadioLink(radio_url or f'http://127.0.0.1:{self.radio_port}')
        self.desk_server = create_desk_server(
            self.desk_dir, 0, radio_link=link, start_reconciler=self.reconcile_desk)
        self.desk_thread = _serve_in_thread(self.desk_server)

    def stop_desk(self):
        if self.desk_server is not None:
            self._desk_port_saved = self.desk_server.server_port
            self.desk_server.shutdown()
            self.desk_thread.join(timeout=5)
            self.desk_server.server_close()
        self.desk_server = None
        self.desk_thread = None

    def restart_desk(self):
        self.stop_desk()
        self.start_desk(f'http://127.0.0.1:{self.radio_port}')

    def close(self):
        if self.desk_server is not None:
            self.stop_desk()
        if self.radio_server is not None:
            self.stop_radio()

    def radio_call(self, method, path, **kwargs):
        return call(self.radio_port, method, path, **kwargs)

    def desk_call(self, path, payload):
        return call(self.desk_port, 'POST', path, payload=payload)

    def setup_program(self, program_id='P', samples=('采访甲', '后文'), delay=0):
        status, body = self.radio_call('POST', '/program',
                                      payload={'program_id': program_id, 'delay': delay})
        assert status == 200, body
        for sequence, sample in enumerate(samples, start=1):
            status, body = self.radio_call('POST', '/ingest', payload={
                'program_id': program_id, 'source_sequence': sequence, 'sample': sample})
            assert status == 200, body

    def register(self, program_id='P', sequence=1, credit='甲'):
        return self.desk_call('/credits', {
            'program_id': program_id, 'source_sequence': sequence, 'credit': credit})

    def change(self, change_id='M', credit='来宾', program_id='P'):
        return self.desk_call('/credit_changes', {
            'program_id': program_id, 'change_id': change_id, 'credit': credit})

    def tick(self, delivery_id, program_id='P'):
        return self.radio_call('POST', '/tick',
                               payload={'program_id': program_id, 'delivery_id': delivery_id})

    def feed(self, first=1, program_id='P'):
        status, body = self.radio_call('GET', '/feed',
                                       query={'program_id': program_id, 'first': first})
        assert status == 200, body
        return body['entries']

    def close_program(self, close_id='C1', program_id='P'):
        return self.radio_call('POST', '/close',
                               payload={'program_id': program_id, 'close_id': close_id})

    def replay(self, replay_id):
        return self.radio_call('GET', '/replay_get', query={'replay_id': replay_id})

    def reserve_held(self, delivery_id='D1', program_id='P'):
        return reserve_air(self.radio_api.workspace, program_id, delivery_id)

    def desk_registration_row(self, program_id='P'):
        with self.desk_server.api.workspace.transaction() as db:
            return dict(db.execute(
                'SELECT * FROM credit_registrations WHERE program_id = ?',
                (program_id,)).fetchone())


def _serve_in_thread(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01},
                             daemon=True)
    thread.start()
    return thread


class CreditScenarioTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='credit-desk-test-')
        self.addCleanup(self.temp.cleanup)
        self.world = CreditWorld(self.temp.name)
        self.addCleanup(self.world.close)

    # ---------------------------------------------------------- scenario A
    def test_correction_first_then_new_name_premieres(self):
        w = self.world
        w.setup_program()
        status, body = w.register()
        self.assertEqual((status, body), (200, {'program_id': 'P', 'source_sequence': 1,
                                               'credit': '甲'}))
        status, changed = w.change()
        self.assertEqual(status, 200, changed)
        self.assertEqual(changed, {'status': 'changed', 'program_id': 'P',
                                   'source_sequence': 1, 'change_id': 'M', 'credit': '来宾'})

        status, d1 = w.tick('D1')
        self.assertEqual(status, 200, d1)
        event = d1['event']
        self.assertEqual((event['source_sequence'], event['credit'], event['change_id']),
                         (1, '来宾', 'M'))
        self.assertEqual(event['delivery_id'], 'D1')

        status, d2 = w.tick('D2')
        self.assertEqual(status, 200, d2)
        self.assertEqual(d2['event']['source_sequence'], 2)
        self.assertNotIn('credit', d2['event'])
        self.assertNotIn('change_id', d2['event'])

        live = w.feed()
        self.assertEqual([[e['listen_sequence'], e['source_sequence']] for e in live],
                         [[1, 1], [2, 2]])
        self.assertEqual(live[0]['credit'], '来宾')
        self.assertEqual(live[0]['change_id'], 'M')
        self.assertEqual(live[0]['delivery_id'], 'D1')
        self.assertEqual(set(live[1]), {
            'program_id', 'listen_sequence', 'source_sequence', 'delivery_id',
            'planned_tick', 'sample', 'received_tick'})

        closed_status, closed = w.close_program()
        self.assertEqual(closed_status, 200)
        self.assertEqual(closed['status'], 'sealed')
        replay_id = closed['replay_id']

        # Reopen both services from their independent directories.
        w.restart_radio()
        w.restart_desk()
        status, archived = w.replay(replay_id)
        self.assertEqual(status, 200, archived)
        self.assertEqual(archived['entries'], live)
        self.assertEqual(archived['entries'][0]['credit'], '来宾')
        self.assertEqual(archived['entries'][0]['change_id'], 'M')
        self.assertEqual(archived['entries'][0]['delivery_id'], 'D1')

        # Same-number same-parameter resumption replays the terminal success.
        status, again = w.change()
        self.assertEqual((status, again), (200, changed))
        status, reg_again = w.register()
        self.assertEqual((status, reg_again), (200, {'program_id': 'P', 'source_sequence': 1,
                                                     'credit': '甲'}))
        # Re-delivery returns the same first receipt.
        status, redelivered = w.tick('D1')
        self.assertEqual(status, 200)
        self.assertEqual(redelivered, d1)
        self.assertEqual(len(w.feed()), 2)

    # ---------------------------------------------------------- scenario B
    def test_old_name_spoken_reply_lost_then_conflict_with_receipt(self):
        w = self.world
        w.setup_program()
        self.assertEqual(w.register()[0], 200)

        faults = Faults()
        faults.drop_tick_reply = True

        def before(method, path, data):
            return not faults.block

        def after(method, path, upstream_status, body):
            if path == '/tick' and faults.drop_tick_reply:
                faults.captured.append((upstream_status, json.loads(body)))
                faults.drop_tick_reply = False
                return False
            return True

        with relay(w.radio_port, before=before, after=after) as link:
            relay_port = link.server_port
            args = {'program_id': 'P', 'delivery_id': 'D1'}
            require_drop(relay_port, args)
            self.assertEqual(len(faults.captured), 1)
            original_receipt = faults.captured[0][1]
            self.assertEqual(faults.captured[0][0], 200)
            self.assertEqual(original_receipt['status'], 'played')
            self.assertEqual(original_receipt['event']['credit'], '甲')
            self.assertIsNone(original_receipt['event']['change_id'])

            # The desk's radio verification is now unreachable through the
            # faulty link; the reserved qualification was announced earlier.
            w.desk_server.api.radio.set_base_url(f'http://127.0.0.1:{relay_port}')
            faults.block = True
            status, pending = w.change()
            self.assertEqual((status, pending), (202, {'status': 'pending',
                                                        'program_id': 'P', 'change_id': 'M'}))
            status, pending_again = w.change()
            self.assertEqual(status, 202)
            self.assertEqual(pending_again, pending)

            # Contact restored: same M verifies the played frame and rejects
            # with the original D1 success receipt.
            faults.block = False
            status, conflict = w.change()
            self.assertEqual(status, 409, conflict)
            self.assertEqual(conflict['status'], 'conflict')
            self.assertEqual(conflict['reason'], 'already_played')
            self.assertEqual(conflict['program_id'], 'P')
            self.assertEqual(conflict['change_id'], 'M')
            self.assertEqual(conflict['receipt'], original_receipt)
            self.assertEqual(conflict['receipt']['event']['source_sequence'], 1)

            # The rejection is durable: radio unreachable, same M re-fetches it.
            w.stop_radio()
            status, conflict_replay = w.change()
            self.assertEqual(status, 409)
            self.assertEqual(conflict_replay, conflict)

        # Bring the radio back and prove D1's first receipt is unique and the
        # ledger/replay contain source frame 1 exactly once.
        w.restart_radio()
        status, redelivered = w.tick('D1')
        self.assertEqual(status, 200)
        self.assertEqual(redelivered, original_receipt)
        status, d2 = w.tick('D2')
        self.assertEqual(status, 200)
        self.assertEqual(d2['event']['source_sequence'], 2)
        live = w.feed()
        self.assertEqual([e['source_sequence'] for e in live], [1, 2])
        self.assertEqual(sum(1 for e in live if e['source_sequence'] == 1), 1)
        closed_status, closed = w.close_program()
        self.assertEqual(closed_status, 200, closed)
        _, archived = w.replay(closed['replay_id'])
        self.assertEqual(archived['entries'], live)

    # ---------------------------------------------------------- scenario C1
    def test_offline_correction_before_qualification_then_new_name(self):
        w = self.world
        w.setup_program()
        self.assertEqual(w.register()[0], 200)

        w.stop_radio()
        status, changed = w.change()
        self.assertEqual(status, 200, changed)
        self.assertEqual(changed, {'status': 'changed', 'program_id': 'P',
                                   'source_sequence': 1, 'change_id': 'M', 'credit': '来宾'})

        w.restart_radio()
        # Same-param resume pushes the adopted binding to the recovered radio.
        status, resumed = w.change()
        self.assertEqual(status, 200, resumed)
        status, d1 = w.tick('D1')
        self.assertEqual(status, 200, d1)
        self.assertEqual((d1['event']['source_sequence'], d1['event']['credit'],
                          d1['event']['change_id']), (1, '来宾', 'M'))
        status, d2 = w.tick('D2')
        self.assertEqual(d2['event']['source_sequence'], 2)

    # ---------------------------------------------------------- scenario C2
    def test_radio_premieres_old_name_when_desk_down_after_reservation(self):
        w = self.world
        w.setup_program()
        self.assertEqual(w.register()[0], 200)
        held = w.reserve_held('D1')
        self.assertEqual(held.queued_source, 1)
        row = w.desk_registration_row()
        self.assertEqual(row['qualification_delivery'], 'D1')

        w.stop_desk()
        status, d1 = w.tick('D1')
        self.assertEqual(status, 200, d1)
        event = d1['event']
        self.assertEqual((event['source_sequence'], event['credit'],
                          event['change_id']), (1, '甲', None))
        live = w.feed()
        self.assertEqual([e['source_sequence'] for e in live], [1])
        self.assertEqual((live[0]['credit'], live[0]['change_id']), ('甲', None))
        closed_status, closed = w.close_program()
        self.assertEqual(closed_status, 200, closed)
        _, archived = w.replay(closed['replay_id'])
        self.assertEqual(archived['entries'], live)

    # ---------------------------------------------------------- scenario C3
    def test_held_delivery_blocks_later_and_resumes_with_new_name(self):
        w = self.world
        w.setup_program()
        self.assertEqual(w.register()[0], 200)
        held = w.reserve_held('D1')
        self.assertEqual(held.delivery_id, 'D1')

        faults = Faults()

        def before(method, path, data):
            return not faults.block

        def after(method, path, upstream_status, body):
            return True

        with relay(w.radio_port, before=before, after=after) as link:
            relay_port = link.server_port
            w.desk_server.api.radio.set_base_url(f'http://127.0.0.1:{relay_port}')

            # D2 must not jump the queue while D1 is reserved-but-uncommitted.
            status, blocked = w.tick('D2')
            self.assertEqual((status, blocked), (202, {'status': 'pending',
                                                        'program_id': 'P', 'delivery_id': 'D2'}))
            self.assertEqual(w.feed(), [])

            # Radio unverifiable from the desk and qualification already handed:
            # M stays pending rather than being established offline.
            faults.block = True
            status, pending = w.change()
            self.assertEqual((status, pending), (202, {'status': 'pending',
                                                        'program_id': 'P', 'change_id': 'M'}))
            faults.block = False

            # Recovery: same M completes; the held D1 still premieres with M.
            status, changed = w.change()
            self.assertEqual(status, 200, changed)
            self.assertEqual(changed['credit'], '来宾')

        status, d1 = w.tick('D1')
        self.assertEqual(status, 200, d1)
        self.assertEqual((d1['event']['source_sequence'], d1['event']['credit'],
                          d1['event']['change_id']), (1, '来宾', 'M'))
        status, d2 = w.tick('D2')
        self.assertEqual(status, 200, d2)
        self.assertEqual(d2['event']['source_sequence'], 2)
        live = w.feed()
        self.assertEqual([[e['listen_sequence'], e['source_sequence']] for e in live],
                         [[1, 1], [2, 2]])
        self.assertEqual((live[0]['credit'], live[0]['change_id']), ('来宾', 'M'))
        closed_status, closed = w.close_program()
        self.assertEqual(closed_status, 200, closed)
        _, archived = w.replay(closed['replay_id'])
        self.assertEqual(archived['entries'], live)

    # ---------------------------------------------------------- scenario D
    def test_formal_omission_rejects_change_and_keeps_frame_out(self):
        w = self.world
        w.setup_program()
        self.assertEqual(w.register()[0], 200)
        status, cut = w.radio_call('POST', '/cut', payload={
            'program_id': 'P', 'cut_id': 'K', 'start': 1, 'stop': 2})
        self.assertEqual(status, 200, cut)
        self.assertEqual((cut['status'], cut['omitted']), ('formal', [1]))

        status, conflict = w.change()
        self.assertEqual(status, 409, conflict)
        self.assertEqual(conflict, {'status': 'conflict', 'program_id': 'P',
                                      'change_id': 'M', 'reason': 'omitted', 'receipt': None})

        # Radio down: the stored rejection is still replayed.
        w.stop_radio()
        status, replay_conflict = w.change()
        self.assertEqual(status, 409)
        self.assertEqual(replay_conflict, conflict)

        w.restart_radio()
        status, again = w.change()
        self.assertEqual(status, 409)
        self.assertEqual(again, conflict)

        status, d1 = w.tick('D1')
        self.assertEqual(status, 200, d1)
        self.assertEqual(d1['event']['source_sequence'], 2)
        self.assertNotIn('credit', d1['event'])
        live = w.feed()
        self.assertEqual([e['source_sequence'] for e in live], [2])
        closed_status, closed = w.close_program()
        self.assertEqual(closed_status, 200, closed)
        _, archived = w.replay(closed['replay_id'])
        self.assertEqual(archived['entries'], live)

    def test_pending_cut_keeps_change_pending_until_formal_omission(self):
        temp = TemporaryDirectory(prefix='credit-cut-pending-')
        self.addCleanup(temp.cleanup)
        link = InterruptedCutLink(Workspace(f'{temp.name}/radio'))
        w = CreditWorld(temp.name, cut_link=link)
        self.addCleanup(w.close)
        w.setup_program()
        self.assertEqual(w.register()[0], 200)

        link.drop_apply_reply = True
        status, pending_cut = w.radio_call('POST', '/cut', payload={
            'program_id': 'P', 'cut_id': 'K', 'start': 1, 'stop': 2})
        self.assertEqual(status, 200)
        self.assertEqual(pending_cut['status'], 'pending')

        status, pending_change = w.change()
        self.assertEqual((status, pending_change), (202, {'status': 'pending',
                                                           'program_id': 'P', 'change_id': 'M'}))

        link.drop_apply_reply = False
        status, receipt = w.radio_call('GET', '/cut_receipt',
                                       query={'program_id': 'P', 'cut_id': 'K'})
        self.assertEqual(status, 200, receipt)
        self.assertEqual((receipt['status'], receipt['omitted']), ('formal', [1]))

        status, conflict = w.change()
        self.assertEqual(status, 409)
        self.assertEqual(conflict['reason'], 'omitted')
        self.assertIsNone(conflict['receipt'])

    # ---------------------------------------------------------- validation
    def test_request_validation_and_identity_conflicts(self):
        w = self.world
        w.setup_program()

        status, body = call(w.desk_port, 'POST', '/credits',
                            payload={'program_id': 'P', 'source_sequence': 1,
                                     'credit': '甲', 'extra': 1})
        self.assertEqual((status, body['error']), (400, 'invalid_parameters'))
        status, body = w.desk_call('/credits', {'program_id': 'P', 'source_sequence': 1})
        self.assertEqual((status, body['error']), (400, 'invalid_parameters'))
        for bad_id in ('P!', '', 'a' * 65):
            status, body = w.desk_call('/credits', {'program_id': bad_id,
                                                     'source_sequence': 1, 'credit': '甲'})
            self.assertEqual(status, 400, (bad_id, body))
        for bad_seq in (0, -1, True, 1.0, '1', 10 ** 20):
            status, body = w.desk_call('/credits', {'program_id': 'P',
                                                     'source_sequence': bad_seq, 'credit': '甲'})
            self.assertEqual(status, 400, (bad_seq, body))
        for bad_credit in ('', '   ', '\n\t', 123, None):
            status, body = w.desk_call('/credits', {'program_id': 'P', 'source_sequence': 1,
                                                     'credit': bad_credit})
            self.assertEqual(status, 400, (bad_credit, body))

        # Unknown program / frame are 404 from the radio and mapped through.
        status, body = w.desk_call('/credits', {'program_id': 'X', 'source_sequence': 1,
                                                 'credit': '甲'})
        self.assertEqual(status, 404, body)
        status, body = w.desk_call('/credits', {'program_id': 'P', 'source_sequence': 99,
                                                 'credit': '甲'})
        self.assertEqual(status, 404, body)

        # Change without a registration is 404.
        status, body = w.desk_call('/credit_changes', {'program_id': 'P', 'change_id': 'M',
                                                        'credit': '来宾'})
        self.assertEqual(status, 404, body)

        self.assertEqual(w.register()[0], 200)
        # Program identity: another frame or another initial credit is 409.
        status, body = w.register(sequence=2, credit='甲')
        self.assertEqual(status, 409, body)
        status, body = w.register(sequence=1, credit='乙')
        self.assertEqual(status, 409, body)
        # Same parameters return the original registration.
        self.assertEqual(w.register(), (200, {'program_id': 'P', 'source_sequence': 1,
                                               'credit': '甲'}))

        self.assertEqual(w.change()[0], 200)
        status, body = w.change(change_id='M2', credit='另一张')
        self.assertEqual(status, 409, body)
        status, body = w.change(change_id='M', credit='异参')
        self.assertEqual(status, 409, body)
        # Same id and parameters replays the established correction.
        self.assertEqual(w.change(), (200, {'status': 'changed', 'program_id': 'P',
                                             'source_sequence': 1, 'change_id': 'M',
                                             'credit': '来宾'}))

        status, body = call(w.desk_port, 'GET', '/nope')
        self.assertEqual(status, 404)
        status, health = call(w.desk_port, 'GET', '/health')
        self.assertEqual((status, health), (200, {}))

        big = b'{"program_id":"P","source_sequence":1,"credit":"' + b'x' * 70000 + b'"}'
        status, _ = call(w.desk_port, 'POST', '/credits', raw_body=big)
        self.assertEqual(status, 400)

    def test_reconciler_pushes_binding_after_radio_recovery(self):
        temp = TemporaryDirectory(prefix='credit-reconcile-')
        self.addCleanup(temp.cleanup)
        w = CreditWorld(temp.name, reconcile_desk=True)
        self.addCleanup(w.close)
        w.setup_program()
        self.assertEqual(w.register()[0], 200)
        w.stop_radio()
        self.assertEqual(w.change()[0], 200)
        w.restart_radio()
        state = None
        for _ in range(60):
            status, body = w.radio_call('GET', '/credit_frame',
                                        query={'program_id': 'P', 'source_sequence': 1})
            if status == 200 and body.get('credit', {}).get('change_id') == 'M':
                state = body
                break
            time.sleep(0.05)
        self.assertIsNotNone(state, 'background reconciler did not sync the correction')
        self.assertEqual(state['credit'], {'credit': '来宾', 'change_id': 'M'})


class LinkFixtureTests(unittest.TestCase):
    def test_check_link_still_passes_with_real_desk(self):
        from radio_lab import check_link
        check_link()


class LegacyCompatibilityTests(unittest.TestCase):
    def test_old_air_events_and_old_replay_shape_keep_original_format(self):
        import sqlite3
        from air.feed import public_entry, read_feed
        from replay import catalog
        from source.service import RadioAPI, initialize_workspace
        from air.cuts import LocalCutLink

        temp = TemporaryDirectory(prefix='credit-legacy-')
        self.addCleanup(temp.cleanup)
        directory = temp.name
        db_path = f'{directory}/radio.sqlite3'
        db = sqlite3.connect(db_path)
        db.executescript('''
            CREATE TABLE programs (
                program_id TEXT PRIMARY KEY, delay INTEGER NOT NULL, state TEXT NOT NULL);
            CREATE TABLE source_frames (
                program_id TEXT NOT NULL, source_sequence INTEGER NOT NULL,
                sample TEXT NOT NULL, received_tick INTEGER NOT NULL,
                PRIMARY KEY (program_id, source_sequence));
            CREATE TABLE program_clocks (program_id TEXT PRIMARY KEY, tick INTEGER NOT NULL);
            CREATE TABLE deliveries (
                delivery_id TEXT PRIMARY KEY, program_id TEXT NOT NULL,
                planned_tick INTEGER NOT NULL, queued_source INTEGER, status TEXT NOT NULL);
            CREATE TABLE delivery_results (
                delivery_id TEXT PRIMARY KEY, program_id TEXT NOT NULL,
                listen_sequence INTEGER, next_due_tick TEXT);
            CREATE TABLE air_events (
                program_id TEXT NOT NULL, listen_sequence INTEGER NOT NULL,
                source_sequence INTEGER NOT NULL, delivery_id TEXT NOT NULL,
                planned_tick INTEGER NOT NULL, sample TEXT NOT NULL,
                PRIMARY KEY (program_id, listen_sequence),
                UNIQUE (program_id, source_sequence), UNIQUE (delivery_id));
        ''')
        db.execute("INSERT INTO programs VALUES ('P', 0, 'sealed')")
        db.execute("INSERT INTO source_frames VALUES ('P', 1, '旧样本', 0)")
        db.execute("INSERT INTO program_clocks VALUES ('P', 1)")
        db.execute("INSERT INTO deliveries VALUES ('D1', 'P', 1, 1, 'played')")
        db.execute("INSERT INTO delivery_results VALUES ('D1', 'P', 1, NULL)")
        db.execute("INSERT INTO air_events VALUES ('P', 1, 1, 'D1', 1, '旧样本')")
        db.commit()
        db.close()

        workspace = initialize_workspace(directory)
        api = RadioAPI(workspace, LocalCutLink(workspace))
        with workspace.transaction() as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(air_events)')}
        self.assertTrue({'credit', 'change_id'} <= columns)

        # A legacy manifest stored with the original seven-field entries.
        legacy_entries = [{
            'program_id': 'P', 'listen_sequence': 1, 'source_sequence': 1,
            'delivery_id': 'D1', 'planned_tick': 1, 'sample': '旧样本',
            'received_tick': 0}]
        with workspace.transaction(write=True) as db:
            db.execute('INSERT INTO replays VALUES (?, ?, ?)',
                       ('P.C1', 'P', json.dumps(legacy_entries, ensure_ascii=False)))
        manifest = api.replay_get('P.C1')
        self.assertEqual(manifest['entries'], legacy_entries)
        self.assertEqual(set(manifest['entries'][0]), set(legacy_entries[0]))

        with workspace.transaction() as db:
            entries = read_feed(db, 'P', 1)
        self.assertEqual(set(public_entry(entries[0])), set(legacy_entries[0]))


if __name__ == '__main__':
    unittest.main()
