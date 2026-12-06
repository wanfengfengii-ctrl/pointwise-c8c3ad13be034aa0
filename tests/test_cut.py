from tests.support import RadioTestCase, positions, scenario


class TestCut(RadioTestCase):
    def test_reject_cut_over_missing_frame(self):
        self.program()
        self.record(3)
        self.assertEqual(self.cut(2, 5, status=404)['error'], 'missing_frame')
        self.assertEqual(self.cut_receipt(status=404)['error'], 'unknown_cut')
        self.cut(3, 2, cut_id='Invalid', status=400)
        self.cut(True, 2, cut_id='Boolean', status=400)
        for delivery in ('D1', 'D2', 'D3'):
            self.tick(delivery)
        self.assertEqual(positions(self.feed()), [[1, 1], [2, 2], [3, 3]])

    def test_cut_before_air(self):
        self.program()
        self.record(5)
        receipt = self.cut(2, 4)
        self.assertEqual(receipt, {'program_id': 'P', 'cut_id': 'K1', 'status': 'formal',
                                   'start': 2, 'stop': 4, 'played': [], 'omitted': [2, 3]})
        self.assertEqual(self.cut(3, 5, status=409)['error'], 'cut_conflict')
        self.assertEqual(self.cut_receipt(), receipt)
        self.assertEqual(self.cut(2, 4), receipt)
        originals = self.call('GET', '/preview', program_id='P', start=2, stop=4)['frames']
        self.assertEqual([entry['source_sequence'] for entry in originals], [2, 3])
        for delivery in ('D1', 'D2', 'D3'):
            self.tick(delivery)
        self.assertEqual(positions(self.feed()), [[1, 1], [2, 4], [3, 5]])
        self.assertEqual(positions(self.feed(first=2)), [[2, 4], [3, 5]])
        self.assertEqual(self.feed(first=4), [])
        self.assertEqual(self.feed(first=5, status=400)['error'], 'invalid_feed_position')
        self.feed(first=0, status=400)

    def test_partial_cut_with_queued_delivery(self):
        self.prepare_incident()
        self.reserve('D12')
        self.commit_without_acknowledgment('D12')
        self.assertEqual(positions(self.feed(first=10)), [[10, 10], [11, 11]])
        self.assertEqual(self.reserve('D13').queued_source, 12)
        receipt = self.cut(11, 14)
        self.assertEqual(receipt['status'], 'formal')
        partition = {'played': receipt['played'], 'omitted': receipt['omitted']}
        self.assertEqual(partition, {'played': [11], 'omitted': [12, 13]})
        late = self.tick('D13')
        self.assertEqual((late['event']['source_sequence'], late['event']['listen_sequence']), (14, 12))
        self.assertEqual(self.tick('D13'), late)
        self.assertEqual(self.tick('D12')['event']['source_sequence'], 11)
        self.assertEqual(self.cut_receipt(), receipt)
        live = self.feed(first=10)
        expected = [[10, 10], [11, 11], [12, 14]]
        self.assertEqual(positions(live), expected)
        closed = self.close()
        self.restart()
        archived = self.replay(closed['replay_id'])['entries'][9:]
        self.assertEqual(archived, live)
        scenario('V5', {'range': [11, 14], 'committed_without_ack': 11, 'queued_source': 12},
                 {'played': [11], 'omitted': [12, 13]}, partition, expected, positions(archived),
                 ['air/ledger.py', 'air/cuts.py', 'air/eligibility.py', 'edit/reconcile.py', 'replay/assemble.py'],
                 '11 在删段生效前已有实播，12 和 13 省略，14 接占可听序 12。回听尾部与此三张实播一致。')

    def test_lost_cut_response_and_reopen(self):
        self.program()
        self.record(5)
        self.link.drop_apply_reply = True
        pending = self.cut(2, 4)
        self.assertEqual(pending, {'program_id': 'P', 'cut_id': 'K1', 'start': 2, 'stop': 4, 'status': 'pending'})
        self.restart()
        self.link.block_lookup = True
        unknown = self.cut_receipt()
        self.assertEqual(unknown, pending)
        self.link.block_lookup = False
        formal = self.cut_receipt()
        self.assertEqual((formal['status'], formal['played'], formal['omitted']), ('formal', [], [2, 3]))
        self.assertEqual(self.cut(2, 4), formal)
        self.assertEqual(self.cut(3, 5, status=409)['error'], 'cut_conflict')
        for delivery in ('D1', 'D2', 'D3'):
            self.tick(delivery)
        actual = positions(self.feed())
        self.assertEqual(actual, [[1, 1], [2, 4], [3, 5]])
        scenario('V6', {'range': [2, 4], 'lost_reply': True, 'reopened': True},
                 ['pending', 'formal'], [unknown['status'], formal['status']],
                 [[1, 1], [2, 4], [3, 5]], actual,
                 ['edit/orders.py', 'air/cuts.py', 'edit/reconcile.py', 'air/feed.py'],
                 '未查实的请求无正式回执，恢复查回后只省略原区间的 2 和 3。')

    def test_cut_wins_before_first_delivery_with_lost_response(self):
        self.prepare_incident()
        self.assertEqual(self.reserve('D12').queued_source, 11)
        self.link.drop_apply_reply = True
        pending = self.cut(11, 14)
        self.restart()
        self.link.block_lookup = True
        self.assertEqual(self.cut_receipt(), pending)
        late = self.tick('D12')
        self.assertEqual((late['event']['source_sequence'], late['event']['listen_sequence']), (14, 11))
        self.link.block_lookup = False
        formal = self.cut_receipt()
        self.assertEqual((formal['played'], formal['omitted']), ([], [11, 12, 13]))
        self.assertEqual(self.cut(11, 14), formal)
        self.assertEqual(positions(self.feed(first=10)), [[10, 10], [11, 14]])

    def test_order_registration_does_not_fix_air_boundary(self):
        self.prepare_incident()
        self.link.block_apply = True
        pending = self.cut(11, 14)
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(self.cut_receipt(), pending)
        self.reserve('D12')
        self.commit_without_acknowledgment('D12')
        self.assertEqual(self.reserve('D13').queued_source, 12)
        self.restart()
        receipt = self.cut(11, 14)
        self.assertEqual((receipt['played'], receipt['omitted']), ([11], [12, 13]))
        self.assertEqual(self.tick('D13')['event']['source_sequence'], 14)
        self.assertEqual(positions(self.feed(first=10)), [[10, 10], [11, 11], [12, 14]])

    def test_retry_committed_delivery(self):
        self.prepare_incident()
        self.reserve('D12')
        self.commit_without_acknowledgment('D12')
        original_feed = self.feed()
        self.restart()
        original = self.tick('D12')
        self.assertEqual((original['tick'], original['event']['source_sequence'],
                          original['event']['listen_sequence']), (12, 11, 11))
        self.assertEqual(self.tick('D12'), original)
        self.assertEqual(self.program(delay=2)['current_tick'], 12)
        self.assertEqual(self.feed(), original_feed)
        self.assertEqual(self.tick('D13')['event']['source_sequence'], 12)

    def test_unknown_order(self):
        self.program()
        self.assertEqual(self.cut_receipt('Missing', status=404)['error'], 'unknown_cut')

    def test_overlapping_orders_preserve_original_receipt(self):
        self.program()
        self.record(5)
        self.tick('D1')
        first = self.cut(1, 4)
        second = self.cut(3, 5, cut_id='K2')
        self.assertEqual((first['played'], first['omitted']), ([1], [2, 3]))
        self.assertEqual((second['played'], second['omitted']), ([], [3, 4]))
        self.assertEqual(self.tick('D2')['event']['source_sequence'], 5)
        self.assertEqual(self.cut_receipt(), first)
        self.assertEqual(self.cut_receipt('K2'), second)
