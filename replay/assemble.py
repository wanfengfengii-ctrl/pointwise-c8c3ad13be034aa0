from air.feed import FeedEntry, read_feed
from source.frames import get_source_frame


ReplayEntry = FeedEntry


def assemble_replay(db, program_id) -> tuple[ReplayEntry, ...]:
    entries = read_feed(db, program_id, first=1)
    previous_source = 0
    for sequence, entry in enumerate(entries, start=1):
        if entry.program_id != program_id or entry.listen_sequence != sequence:
            raise RuntimeError('air ledger is not contiguous for the program')
        if entry.source_sequence <= previous_source:
            raise RuntimeError('air ledger source positions are not increasing')
        frame = get_source_frame(db, program_id, entry.source_sequence)
        if (frame.sample, frame.received_tick) != (entry.sample, entry.received_tick):
            raise RuntimeError('air ledger does not match the recorded source')
        previous_source = entry.source_sequence
    return entries
