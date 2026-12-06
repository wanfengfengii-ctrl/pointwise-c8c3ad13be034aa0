from dataclasses import dataclass

from air.ledger import next_listen_sequence, read_air_events
from source.frames import get_source_frame
from source.program import get_program
from source.storage import ServiceError, integer


@dataclass(frozen=True)
class FeedEntry:
    program_id: str
    listen_sequence: int
    source_sequence: int
    delivery_id: str
    planned_tick: int
    sample: str
    received_tick: int


def read_feed(db, program_id, first):
    get_program(db, program_id)
    integer(first, 'first', minimum=1)
    if first > next_listen_sequence(db, program_id):
        raise ServiceError(400, 'invalid_feed_position', 'first is beyond the end of the feed')
    entries = []
    for event in read_air_events(db, program_id, first):
        source = get_source_frame(db, event.program_id, event.source_sequence)
        entries.append(FeedEntry(event.program_id, event.listen_sequence, event.source_sequence,
                                 event.delivery_id, event.planned_tick, event.sample, source.received_tick))
    return tuple(entries)
