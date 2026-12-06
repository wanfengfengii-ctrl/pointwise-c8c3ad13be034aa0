from source.service import initialize_workspace
from tests.support import RadioTestCase, positions, scenario


class TestSource(RadioTestCase):
    def test_preview_in_source_order(self):
        self.program(delay=4)
        self.record(3)
        result = self.call('GET', '/preview', program_id='P', start=2, stop=4)
        self.assertEqual(result['frames'], [
            {'program_id': 'P', 'source_sequence': 2, 'sample': '采访 2', 'received_tick': 0},
            {'program_id': 'P', 'source_sequence': 3, 'sample': '采访 3', 'received_tick': 0},
        ])
        self.assertEqual(self.feed(), [])

    def test_half_open_bounds(self):
        self.program()
        self.record(3)
        result = self.call('GET', '/preview', program_id='P', start=1, stop=3)
        self.assertEqual([frame['sample'] for frame in result['frames']], ['采访 1', '采访 2'])
        for start, stop in ((0, 2), (2, 2), (3, 2), ('x', 2)):
            with self.subTest(start=start, stop=stop):
                self.call('GET', '/preview', status=400, program_id='P', start=start, stop=stop)
        self.assertEqual(self.call('GET', '/preview', status=404, program_id='P', start=3, stop=5)['error'],
                         'missing_frame')

    def test_ingest_sequence(self):
        self.program()
        original = self.record(1)[0]
        for sequence in (1, 3):
            self.assertEqual(self.call('POST', '/ingest', status=409, program_id='P',
                                       source_sequence=sequence, sample='replacement')['error'],
                             'source_sequence_conflict')
        self.tick('D1')
        second = self.call('POST', '/ingest', program_id='P', source_sequence=2, sample='第二帧')
        self.assertEqual(second['received_tick'], 1)
        self.assertEqual(self.call('GET', '/preview', program_id='P', start=1, stop=3)['frames'],
                         [original, second])

    def test_reinitialize_preserves_work(self):
        self.program(delay=2)
        first = self.record(1)[0]
        empty = self.tick('D1')
        initialize_workspace(self.directory)
        self.restart()
        self.assertEqual(self.program(delay=2)['current_tick'], 1)
        self.assertEqual(self.call('GET', '/preview', program_id='P', start=1, stop=2)['frames'], [first])
        self.assertEqual(self.tick('D1'), empty)
        self.assertEqual(self.tick('D2')['event']['source_sequence'], 1)
        self.assertEqual(self.call('POST', '/program', status=409, program_id='P', delay=3)['error'],
                         'program_conflict')
        for delay in (-1, True, 0.5):
            self.call('POST', '/program', status=400, program_id='X', delay=delay)

    def test_delay_blocks_early_air(self):
        self.program(delay=2)
        self.record(1)
        early = self.tick('D1')
        self.assertEqual(early, {'program_id': 'P', 'delivery_id': 'D1', 'tick': 1,
                                 'status': 'empty', 'event': None, 'next_due_tick': 2})
        self.assertEqual(self.feed(), [])
        self.assertEqual(self.program(delay=2)['current_tick'], 1)
        exact = self.tick('D2')
        self.assertEqual((exact['tick'], exact['status'], exact['event']['source_sequence']), (2, 'played', 1))
        self.assertEqual(self.program(delay=2)['current_tick'], 2)
        heard = positions(self.feed())
        self.assertEqual(heard, [[1, 1]])
        scenario('V2.ExactDelayBoundary', {'received_tick': 0, 'delay': 2, 'ticks': [1, 2]},
                 ['empty', 'played'], [early['status'], exact['status']], [[1, 1]], heard,
                 ['buffer/window.py', 'air/advance.py', 'air/feed.py'],
                 '第 0 拍收录加 2 拍延时，拍 1 未到期，拍 2 的第一帧取得可听序 1。')

    def test_zero_delay_and_empty_slot(self):
        self.program()
        empty = self.tick('D1')
        self.assertIsNone(empty['next_due_tick'])
        frame = self.record(1)[0]
        self.assertEqual(frame['received_tick'], 1)
        self.assertEqual(self.tick('D1'), empty)
        self.assertEqual(self.program()['current_tick'], 1)
        self.assertEqual(self.tick('D2')['event']['listen_sequence'], 1)
        self.assertEqual(positions(self.feed()), [[1, 1]])

    def test_original_delivery_program_parameter(self):
        self.call('POST', '/tick', status=404, program_id='X', delivery_id='D')
        self.program()
        self.program(program_id='Q')
        self.tick('D')
        error = self.call('POST', '/tick', status=409, program_id='Q', delivery_id='D')
        self.assertEqual(error['error'], 'delivery_conflict')
        self.assertEqual(self.program(program_id='Q')['current_tick'], 0)
