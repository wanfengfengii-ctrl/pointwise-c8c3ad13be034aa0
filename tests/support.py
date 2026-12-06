import json
import unittest
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode

from air.advance import commit_delivery, reserve_air
from air.cuts import LocalCutLink
from source.service import create_server
from source.storage import Workspace


class InterruptedCutLink(LocalCutLink):
    """Interrupt exchanges around the real durable air-side operation."""

    block_apply = False
    drop_apply_reply = False
    block_lookup = False

    def apply(self, program_id, cut_id, interval):
        if self.block_apply:
            raise ConnectionError('cut command did not arrive')
        committed = super().apply(program_id, cut_id, interval)
        if self.drop_apply_reply:
            raise ConnectionError('cut response did not arrive')
        return committed

    def lookup(self, program_id, cut_id):
        if self.block_lookup:
            raise ConnectionError('cut lookup is unavailable')
        return super().lookup(program_id, cut_id)


class Loopback:
    def __init__(self, directory, *, cut_link=None):
        self.server = create_server(directory, cut_link=cut_link)
        self.thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, error, traceback):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    @property
    def workspace(self):
        return self.server.api.workspace

    def request(self, method, path, **parameters):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            if method == 'GET':
                connection.request(method, path + '?' + urlencode(parameters))
            else:
                body = json.dumps(parameters).encode('utf-8')
                connection.request(method, path, body=body, headers={'Content-Type': 'application/json'})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()


def positions(entries):
    return [[entry['listen_sequence'], entry['source_sequence']] for entry in entries]


def scenario(case_id, inputs, expected, actual, downstream_expected, downstream_actual, paths, oracle):
    evidence = {'case_id': case_id, 'input': inputs, 'expected': expected, 'actual': actual,
                'downstream_expected': downstream_expected, 'downstream_actual': downstream_actual,
                'code_paths': paths, 'oracle': oracle}
    print('POINTWISE_SCENARIO ' + json.dumps(evidence, ensure_ascii=False, sort_keys=True), flush=True)


class RadioTestCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='street-radio-test-')
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.radio = None
        self.addCleanup(self.stop)
        self.start()

    def start(self):
        self.link = InterruptedCutLink(Workspace(self.directory))
        self.radio = Loopback(self.directory, cut_link=self.link).__enter__()

    def stop(self):
        if self.radio is not None:
            self.radio.__exit__(None, None, None)
            self.radio = None

    def restart(self):
        self.stop()
        self.start()

    def call(self, method, path, status=200, **params):
        actual_status, body = self.radio.request(method, path, **params)
        self.assertEqual(actual_status, status, body)
        return body

    def program(self, delay=0, program_id='P'):
        return self.call('POST', '/program', program_id=program_id, delay=delay)

    def record(self, count, program_id='P'):
        return [self.call('POST', '/ingest', program_id=program_id, source_sequence=sequence,
                          sample=f'采访 {sequence}') for sequence in range(1, count + 1)]

    def tick(self, delivery_id, program_id='P'):
        return self.call('POST', '/tick', program_id=program_id, delivery_id=delivery_id)

    def reserve(self, delivery_id):
        return reserve_air(self.radio.workspace, 'P', delivery_id)

    def commit_without_acknowledgment(self, delivery_id):
        commit_delivery(self.radio.workspace, 'P', delivery_id)

    def cut(self, start, stop, cut_id='K1', status=200):
        return self.call('POST', '/cut', status=status, program_id='P', cut_id=cut_id, start=start, stop=stop)

    def cut_receipt(self, cut_id='K1', status=200):
        return self.call('GET', '/cut_receipt', status=status, program_id='P', cut_id=cut_id)

    def feed(self, first=1, status=200):
        body = self.call('GET', '/feed', status=status, program_id='P', first=first)
        return body['entries'] if status == 200 else body

    def close(self, close_id='C1', status=200):
        return self.call('POST', '/close', status=status, program_id='P', close_id=close_id)

    def replay(self, replay_id, status=200):
        return self.call('GET', '/replay_get', status=status, replay_id=replay_id)

    def prepare_incident(self):
        self.program(delay=2)
        self.record(14)
        self.assertEqual(self.tick('D1')['status'], 'empty')
        for sequence in range(1, 11):
            receipt = self.tick(f'D{sequence + 1}')
            self.assertEqual((receipt['event']['listen_sequence'], receipt['event']['source_sequence']),
                             (sequence, sequence))
