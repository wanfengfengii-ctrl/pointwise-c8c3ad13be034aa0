from air.cuts import read_omitted_sources
from air.ledger import read_air_events
from buffer.readiness import Readiness, assess_readiness


def read_air_exclusions(db, program_id):
    aired = {event.source_sequence for event in read_air_events(db, program_id)}
    return aired, read_omitted_sources(db, program_id)


def select_air_candidate(db, program, delivery):
    if program.state == 'sealed':
        return Readiness(None, None)
    aired, omitted = read_air_exclusions(db, program.program_id)
    return assess_readiness(db, program, delivery.planned_tick, aired, omitted)
