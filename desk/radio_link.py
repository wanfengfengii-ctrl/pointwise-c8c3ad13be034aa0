"""HTTP client used by the credit desk to talk to the radio service."""

import json
import os
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit


DEFAULT_RADIO_URL = 'http://127.0.0.1:8080'


class RadioUnavailable(Exception):
    """The radio could not be reached or answered in a usable way."""


def resolve_radio_url(directory=None):
    explicit = (os.environ.get('RADIO_BASE_URL') or os.environ.get('RADIO_URL')
                or os.environ.get('CREDIT_RADIO_URL'))
    if explicit:
        return explicit.rstrip('/')
    if directory is not None:
        url_file = Path(directory) / 'radio.url'
        try:
            text = url_file.read_text(encoding='utf-8').strip()
        except OSError:
            text = ''
        if text:
            return text.rstrip('/')
    return DEFAULT_RADIO_URL


class HttpRadioLink:
    def __init__(self, base_url=None, timeout=2.0):
        self.base_url = (base_url or DEFAULT_RADIO_URL).rstrip('/')
        self.timeout = timeout

    def set_base_url(self, base_url):
        self.base_url = base_url.rstrip('/')

    def _connection(self):
        target = urlsplit(self.base_url)
        host = target.hostname or '127.0.0.1'
        port = target.port or (443 if target.scheme == 'https' else 80)
        return HTTPConnection(host, port, timeout=self.timeout), target.path.rstrip('/')

    def request(self, method, path, payload=None, query=None):
        connection, prefix = self._connection()
        target = prefix + path
        if query:
            target += '?' + urlencode(query)
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            status = response.status
        except (OSError, TimeoutError, json.JSONDecodeError) as error:
            raise RadioUnavailable(f'radio link failed: {error}') from error
        finally:
            connection.close()
        try:
            parsed = json.loads(raw.decode('utf-8')) if raw else {}
        except (ValueError, UnicodeDecodeError) as error:
            raise RadioUnavailable('radio answered with invalid JSON') from error
        return status, parsed

    def frame_state(self, program_id, source_sequence):
        return self.request('GET', '/credit_frame',
                            query={'program_id': program_id, 'source_sequence': source_sequence})

    def tick_receipt(self, program_id, delivery_id):
        return self.request('POST', '/tick',
                            payload={'program_id': program_id, 'delivery_id': delivery_id})

    def bind_credit(self, program_id, source_sequence, credit, change_id):
        return self.request('POST', '/credit_bind', payload={
            'program_id': program_id, 'source_sequence': source_sequence,
            'credit': credit, 'change_id': change_id})
