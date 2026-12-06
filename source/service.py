import argparse
import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from air import cuts as air_cuts, ledger, receipts as air_receipts
from air.advance import PendingTick, advance_air
from air.cuts import LocalCutLink
from air.credits import SCHEMA as credit_schema, bind_frame_credit, frame_credit_state
from air.desk_link import resolve_desk_base_url
from air.feed import public_entry, public_event, read_feed
from buffer import clock, queue
from edit import orders, receipts as cut_receipts
from edit.cut import submit_cut
from edit.reconcile import reconcile_cut
from replay import catalog, close
from source import frames, program
from source.ingest import ingest_frame
from source.preview import preview_source
from source.ranges import parse_source_range
from source.storage import ServiceError, Workspace, identifier, integer


ROUTES = {
    ('POST', '/program'): ('program', ('program_id', 'delay')),
    ('POST', '/ingest'): ('ingest', ('program_id', 'source_sequence', 'sample')),
    ('GET', '/preview'): ('preview', ('program_id', 'start', 'stop')),
    ('POST', '/cut'): ('cut', ('program_id', 'cut_id', 'start', 'stop')),
    ('GET', '/cut_receipt'): ('cut_receipt', ('program_id', 'cut_id')),
    ('POST', '/tick'): ('tick', ('program_id', 'delivery_id')),
    ('GET', '/feed'): ('feed', ('program_id', 'first')),
    ('POST', '/close'): ('close', ('program_id', 'close_id')),
    ('GET', '/replay_get'): ('replay_get', ('replay_id',)),
    ('GET', '/credit_frame'): ('credit_frame', ('program_id', 'source_sequence')),
    ('POST', '/credit_bind'): ('credit_bind', ('program_id', 'source_sequence', 'credit', 'change_id')),
}
MAX_BODY = 65536


def initialize_workspace(directory):
    workspace = Workspace(directory)
    workspace.initialize((program.SCHEMA, frames.SCHEMA, clock.SCHEMA, queue.SCHEMA,
                          ledger.SCHEMA, air_receipts.SCHEMA, air_cuts.SCHEMA,
                          orders.SCHEMA, cut_receipts.SCHEMA, catalog.SCHEMA, close.SCHEMA,
                          credit_schema))
    _migrate_credit_columns(workspace)
    return workspace


def _migrate_credit_columns(workspace):
    """Add credit columns to air_events databases created before the feature."""
    with workspace.transaction(write=True) as db:
        columns = {row['name'] for row in db.execute('PRAGMA table_info(air_events)')}
        if 'credit' not in columns:
            db.execute('ALTER TABLE air_events ADD COLUMN credit TEXT')
        if 'change_id' not in columns:
            db.execute('ALTER TABLE air_events ADD COLUMN change_id TEXT')


def _query_integer(value, name):
    if not value or len(value) > 19 or not value.isascii() or not value.isdecimal():
        raise ServiceError(400, 'invalid_integer', f'{name} must be a decimal integer')
    return int(value)


class RadioAPI:
    def __init__(self, workspace, cut_link):
        self.workspace = workspace
        self.cut_link = cut_link

    def program(self, program_id, delay):
        with self.workspace.transaction(write=True) as db:
            opened = program.open_program(db, program_id, delay)
            return {**asdict(opened), 'current_tick': clock.read_program_tick(db, program_id),
                    'preview_path': '/preview'}

    def ingest(self, program_id, source_sequence, sample):
        with self.workspace.transaction(write=True) as db:
            return asdict(ingest_frame(db, program_id, source_sequence, sample))

    def preview(self, program_id, start, stop):
        interval = parse_source_range(_query_integer(start, 'start'), _query_integer(stop, 'stop'))
        with self.workspace.transaction() as db:
            return {'frames': [asdict(frame) for frame in preview_source(db, program_id, interval)]}

    def cut(self, program_id, cut_id, start, stop):
        return submit_cut(self.workspace, self.cut_link, program_id, cut_id, start, stop).payload()

    def cut_receipt(self, program_id, cut_id):
        identifier(cut_id, 'cut_id')
        return reconcile_cut(self.workspace, self.cut_link, program_id, cut_id).payload()

    def tick(self, program_id, delivery_id):
        receipt = advance_air(self.workspace, program_id, delivery_id)
        payload = asdict(receipt)
        if payload.get('event') is not None:
            payload['event'] = public_event(receipt.event)
        return payload

    def feed(self, program_id, first):
        with self.workspace.transaction() as db:
            return {'entries': [public_entry(entry)
                               for entry in read_feed(db, program_id, _query_integer(first, 'first'))]}

    def close(self, program_id, close_id):
        return close.close_program(self.workspace, program_id, close_id)

    def replay_get(self, replay_id):
        with self.workspace.transaction() as db:
            manifest = catalog.get_replay(db, replay_id)
            return {'replay_id': manifest.replay_id, 'program_id': manifest.program_id,
                    'entries': [public_entry(entry) for entry in manifest.entries]}

    def credit_frame(self, program_id, source_sequence):
        sequence = _query_integer(source_sequence, 'source_sequence')
        with self.workspace.transaction() as db:
            state = frame_credit_state(db, program_id, sequence)
        if state is None:
            raise ServiceError(404, 'missing_frame', 'source frame does not exist')
        return state

    def credit_bind(self, program_id, source_sequence, credit, change_id):
        sequence = integer(source_sequence, 'source_sequence', minimum=1)
        if change_id is not None:
            identifier(change_id, 'change_id')
        with self.workspace.transaction(write=True) as db:
            program.get_program(db, program_id)
            if db.execute('SELECT 1 FROM source_frames WHERE program_id = ? AND source_sequence = ?',
                          (program_id, sequence)).fetchone() is None:
                raise ServiceError(404, 'missing_frame', 'source frame does not exist')
            bound = bind_frame_credit(db, program_id, sequence, credit, change_id)
        return asdict(bound)


class RadioRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._handle('GET')

    def do_POST(self):
        self._handle('POST')

    def _read_body(self):
        length = self.headers.get('Content-Length', '')
        if not length.isascii() or not length.isdecimal() or len(length) > 5:
            raise ServiceError(400, 'invalid_body', 'a JSON request body is required')
        size = int(length)
        if not 0 < size <= MAX_BODY:
            raise ServiceError(400, 'invalid_body', 'request body size is out of range')
        try:
            result = json.loads(self.rfile.read(size).decode('utf-8'))
        except (ValueError, RecursionError) as error:
            raise ServiceError(400, 'invalid_body', 'request body must be UTF-8 JSON') from error
        if not isinstance(result, dict):
            raise ServiceError(400, 'invalid_body', 'request body must be a JSON object')
        return result

    def _read_query(self, query):
        try:
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                              encoding='utf-8', errors='strict', max_num_fields=8)
        except ValueError as error:
            raise ServiceError(400, 'invalid_query', 'query parameters are invalid') from error
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ServiceError(400, 'invalid_query', 'query parameters must be unique')
        return values

    def _dispatch(self, method):
        try:
            target = urlsplit(self.path)
        except ValueError as error:
            raise ServiceError(400, 'invalid_target', 'request target is invalid') from error
        route = ROUTES.get((method, target.path))
        if route is None:
            allowed = [verb for verb, path in ROUTES if path == target.path]
            if allowed:
                raise ServiceError(405, 'invalid_method', f'{target.path} uses {allowed[0]}')
            raise ServiceError(404, 'unknown_route', 'route does not exist')
        action, fields = route
        if method == 'POST' and target.query:
            raise ServiceError(400, 'invalid_query', 'POST parameters belong in the JSON body')
        arguments = self._read_body() if method == 'POST' else self._read_query(target.query)
        if set(arguments) != set(fields):
            raise ServiceError(400, 'invalid_parameters', 'required parameters are ' + ', '.join(fields))
        if 'program_id' in arguments:
            identifier(arguments['program_id'], 'program_id')
        return getattr(self.server.api, action)(**arguments)

    def _handle(self, method):
        try:
            reply = self._dispatch(method)
            status = 200
        except PendingTick as pending:
            status = 202
            reply = {'status': 'pending', 'program_id': pending.program_id,
                     'delivery_id': pending.delivery_id}
        except ServiceError as error:
            status = error.status
            reply = {'error': error.code, 'message': str(error)}
        except Exception:
            self.server.handle_error(self.request, self.client_address)
            status = 500
            reply = {'error': 'internal_error', 'message': 'the request could not be completed'}
        body = json.dumps(reply, ensure_ascii=True).encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


class RadioHTTPServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, port, api):
        self.api = api
        super().__init__(('127.0.0.1', port), RadioRequestHandler)


def create_server(directory, port=0, *, cut_link=None, desk_base_url=None):
    workspace = initialize_workspace(directory)
    if cut_link is None:
        cut_link = LocalCutLink(workspace)
    workspace.desk_base_url = desk_base_url or resolve_desk_base_url(directory)
    return RadioHTTPServer(port, RadioAPI(workspace, cut_link))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run the delayed radio service on loopback')
    parser.add_argument('--workspace', default='.radio')
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be from 0 to 65535')
    with create_server(args.workspace, args.port) as server:
        print(f'Listening on 127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
