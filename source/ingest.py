from buffer.clock import read_program_tick
from source.frames import SourceFrame, append_source_frame, next_source_sequence
from source.program import get_program
from source.storage import MAX_INTEGER, ServiceError, integer


def ingest_frame(db, program_id, source_sequence, sample):
    program = get_program(db, program_id)
    if program.state != 'recording':
        raise ServiceError(409, 'recording_stopped', 'program no longer accepts source frames')
    integer(source_sequence, 'source_sequence', minimum=1, maximum=MAX_INTEGER - 1)
    if not isinstance(sample, str):
        raise ServiceError(400, 'invalid_sample', 'sample must be UTF-8 text')
    try:
        sample.encode('utf-8')
    except UnicodeEncodeError as error:
        raise ServiceError(400, 'invalid_sample', 'sample must be UTF-8 text') from error
    expected = next_source_sequence(db, program_id)
    if expected != source_sequence:
        raise ServiceError(409, 'source_sequence_conflict', f'next source sequence is {expected}')
    return append_source_frame(
        db, SourceFrame(program_id, source_sequence, sample, read_program_tick(db, program_id)),
    )
