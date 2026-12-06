from tests.support import RadioTestCase, positions, scenario


class TestReplay(RadioTestCase):
    def test_reopen_frozen_program(self):
        self.program()
        self.record(5)
        self.cut(2, 4)
        self.tick('D1')
        prior = self.tick('D2')
        self.tick('D3')
        live = self.feed()
        result = self.close()
        saved = self.replay(result['replay_id'])
        expected = [[1, 1], [2, 4], [3, 5]]
        self.assertEqual(positions(saved['entries']), expected)
        self.assertEqual(saved['entries'], live)
        self.assertEqual([entry['sample'] for entry in saved['entries']], ['采访 1', '采访 4', '采访 5'])
        self.restart()
        reopened = self.replay(result['replay_id'])
        self.assertEqual(reopened, saved)
        self.assertEqual(self.close(), result)
        self.assertEqual(self.close('Different', status=409)['error'], 'close_conflict')
        self.assertEqual(self.program()['state'], 'sealed')
        self.assertEqual(self.tick('D2'), prior)
        self.assertEqual(self.tick('D4')['status'], 'empty')
        self.assertEqual(self.program()['current_tick'], 3)
        self.assertEqual(self.feed(), live)
        self.assertEqual(self.replay('Missing', status=404)['error'], 'unknown_replay')
        scenario('V7.SparseSourceAfterReopen', {'recorded': [1, 2, 3, 4, 5], 'cut': [2, 4]},
                 expected, positions(live), expected, positions(reopened['entries']),
                 ['air/feed.py', 'replay/assemble.py', 'replay/catalog.py'],
                 '按手算实播留下三个非连续源位置，逐项核对重开后可听序、源序和样本。')

    def test_close_waits_for_pending_cut(self):
        self.program()
        self.record(3)
        self.tick('D1')
        self.link.drop_apply_reply = True
        self.assertEqual(self.cut(2, 3)['status'], 'pending')
        result = self.close()
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['pending_cuts'], ['K1'])
        self.assertEqual(result['pending_deliveries'], [])
        self.assertNotIn('replay_id', result)
        self.restart()
        self.assertEqual(self.close(), result)
        error = self.call('POST', '/ingest', status=409, program_id='P', source_sequence=4, sample='later')
        self.assertEqual(error['error'], 'recording_stopped')
        self.assertEqual(self.cut(3, 4, cut_id='NewCut', status=409)['error'], 'editing_closed')
        self.assertEqual(self.cut_receipt()['omitted'], [2])
        self.assertEqual(self.tick('D2')['event']['source_sequence'], 3)
        sealed = self.close()
        self.assertEqual(sealed['status'], 'sealed')
        replay = self.replay(sealed['replay_id'])['entries']
        self.assertEqual(replay, self.feed())
        self.assertEqual(positions(replay), [[1, 1], [2, 3]])
        scenario('V8', {'cut': [2, 3], 'lost_reply_before_close': True}, ['pending', 'sealed'],
                 [result['status'], sealed['status']], [[1, 1], [2, 3]], positions(replay),
                 ['edit/orders.py', 'replay/check.py', 'replay/close.py'],
                 '删段未查实不能封存，查实并实际播出 3 后，回听仅含 1、3。')

    def test_close_distinguishes_held_delivery_from_lost_acknowledgment(self):
        self.program()
        self.record(2)
        self.assertEqual(self.reserve('Held').queued_source, 1)
        waiting = self.close()
        self.assertEqual(waiting['pending_deliveries'], ['Held'])
        self.assertNotIn('replay_id', waiting)
        self.commit_without_acknowledgment('Held')
        self.restart()
        sealed = self.close()
        self.assertEqual(sealed['status'], 'sealed')
        self.assertEqual(positions(self.replay(sealed['replay_id'])['entries']), [[1, 1]])
        replayed_receipt = self.tick('Held')
        self.assertEqual(replayed_receipt['event']['source_sequence'], 1)
        self.assertEqual(self.program()['current_tick'], 1)
        self.assertEqual(positions(self.feed()), [[1, 1]])

    def test_empty_replay(self):
        self.program(delay=10)
        self.record(1)
        self.assertEqual(self.tick('D1')['status'], 'empty')
        result = self.close()
        self.assertEqual(self.replay(result['replay_id'])['entries'], [])
