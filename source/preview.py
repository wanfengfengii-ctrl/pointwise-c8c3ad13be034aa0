from source.frames import read_source_frames
from source.program import get_program
from source.ranges import SourceRange
from source.storage import ServiceError


def preview_source(db, program_id, interval: SourceRange):
    get_program(db, program_id)
    frames = read_source_frames(db, program_id, interval)
    if len(frames) != interval.length():
        raise ServiceError(404, 'missing_frame', 'source range contains a missing frame')
    return frames
