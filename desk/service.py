"""Loopback HTTP entry point for the credit desk (署名席)."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from desk.credits import DeskAPI
from desk.radio_link import HttpRadioLink, resolve_radio_url
from desk.storage import DeskWorkspace
from source.storage import ServiceError


MAX_BODY = 65536

ROUTES = {
    ('POST', '/credits'): ('register_credit', ('program_id', 'source_sequence', 'credit')),
    ('POST', '/credit_changes'): ('submit_change',
                                  ('program_id', 'change_id', 'credit')),
    ('POST', '/internal/qualification'): ('receive_qualification',
                                           ('program_id', 'source_sequence',
                                            'delivery_id', 'planned_tick')),
}


class DeskRequestHandler(BaseHTTPRequestHandler):
    server_version = 'StreetCreditDesk/1.0'

    def do_GET(self):
        if urlsplit(self.path).path == '/health':
            self._write_json(200, {})
            return
        self._write_json(404, {'error': 'unknown_route', 'message': 'route does not exist'})

    def do_POST(self):
        self._handle()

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

    def _handle(self):
        try:
            target = urlsplit(self.path)
            route = ROUTES.get(('POST', target.path))
            if route is None:
                raise ServiceError(404, 'unknown_route', 'route does not exist')
            action, fields = route
            if target.query:
                raise ServiceError(400, 'invalid_query', 'POST parameters belong in the JSON body')
            arguments = self._read_body()
            if set(arguments) != set(fields):
                raise ServiceError(400, 'invalid_parameters',
                                   'required parameters are ' + ', '.join(fields))
            status, reply = getattr(self.server.api, action)(**arguments)
        except ServiceError as error:
            status = error.status
            reply = {'error': error.code, 'message': str(error)}
        except Exception:
            self.server.handle_error(self.request, self.client_address)
            status = 500
            reply = {'error': 'internal_error', 'message': 'the request could not be completed'}
        self._write_json(status, reply)

    def _write_json(self, status, reply):
        body = json.dumps(reply, ensure_ascii=False).encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, fmt, *args):
        # Keep the same concise access-log style as the radio service.
        super().log_message(fmt, *args)


class DeskHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, api):
        self.api = api
        super().__init__(('127.0.0.1', port), DeskRequestHandler)

    def server_close(self):
        try:
            self.api.stop_reconciler()
        finally:
            super().server_close()


def create_desk_server(directory, port=0, *, radio_link=None, radio_url=None,
                       start_reconciler=True):
    workspace = DeskWorkspace(directory).initialize()
    if radio_link is None:
        link = HttpRadioLink(radio_url or resolve_radio_url(workspace.directory))
    else:
        link = radio_link
        if radio_url is not None:
            link.set_base_url(radio_url)
    api = DeskAPI(workspace=workspace, radio_link=link)
    server = DeskHTTPServer(port, api)
    server.database = workspace.database
    if start_reconciler:
        api.start_reconciler()
    return server


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='Run the credit desk loopback service')
    parser.add_argument('--workspace', default='.radio/desk')
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--radio-url', default=None,
                        help='base URL of the radio service (default env or 127.0.0.1:8080)')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be from 0 to 65535')
    server = create_desk_server(args.workspace, args.port, radio_url=args.radio_url)
    print(f'Credit desk listening on 127.0.0.1:{server.server_port} '
          f'radio={server.api.radio.base_url}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
