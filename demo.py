from tempfile import TemporaryDirectory

from tests.support import Loopback, positions, scenario


SAMPLES = ('片头', '采访间歇', '整理话筒', '街坊答话', '片尾')


def call(radio, method, path, **parameters):
    status, body = radio.request(method, path, **parameters)
    if status != 200:
        raise RuntimeError(f'{method} {path} returned {status}: {body}')
    return body


def require_equal(actual, expected):
    if actual != expected:
        raise RuntimeError(f'expected {expected!r}, received {actual!r}')


def main():
    program = {'program_id': 'P'}
    with TemporaryDirectory(prefix='street-radio-demo-') as directory:
        with Loopback(directory) as radio:
            call(radio, 'POST', '/program', **program, delay=2)
            for sequence, sample in enumerate(SAMPLES, start=1):
                call(radio, 'POST', '/ingest', **program, source_sequence=sequence, sample=sample)
            early = call(radio, 'POST', '/tick', **program, delivery_id='D1')
            require_equal((early['tick'], early['status']), (1, 'empty'))
            require_equal(call(radio, 'GET', '/feed', **program, first=1)['entries'], [])
            preview = call(radio, 'GET', '/preview', **program, start=2, stop=5)['frames']
            require_equal([frame['sample'] for frame in preview], ['采访间歇', '整理话筒', '街坊答话'])
            cut = call(radio, 'POST', '/cut', **program, cut_id='K1', start=2, stop=4)
            require_equal((cut['status'], cut['played'], cut['omitted']), ('formal', [], [2, 3]))
            replies = [call(radio, 'POST', '/tick', **program, delivery_id=delivery)
                       for delivery in ('D2', 'D3', 'D4')]
            require_equal(call(radio, 'POST', '/tick', **program, delivery_id='D3'), replies[1])
            live = call(radio, 'GET', '/feed', **program, first=1)['entries']
            expected = [[1, 1], [2, 4], [3, 5]]
            require_equal(positions(live), expected)
            require_equal([entry['sample'] for entry in live], ['片头', '街坊答话', '片尾'])
            closed = call(radio, 'POST', '/close', **program, close_id='C1')
            require_equal(closed['status'], 'sealed')
        with Loopback(directory) as reopened:
            archived = call(reopened, 'GET', '/replay_get', replay_id=closed['replay_id'])
            require_equal(archived['entries'], live)
        scenario('V4', {'samples': SAMPLES, 'delay': 2, 'cut': [2, 4]}, expected, positions(live),
                 expected, positions(archived['entries']),
                 ['buffer/window.py', 'buffer/pending.py', 'edit/cut.py', 'air/advance.py', 'replay/catalog.py'],
                 '第 1 拍未到期。手算删除 2、3 后按源序保留 1、4、5，封存逐项对照实际实播。')
        print(json_summary(closed['replay_id'], archived['entries']))


def json_summary(replay_id, entries):
    rows = [f"{entry['listen_sequence']} | 源帧 {entry['source_sequence']} | {entry['sample']}" for entry in entries]
    return '\n'.join([f'回听 {replay_id}', *rows])


if __name__ == '__main__':
    main()
