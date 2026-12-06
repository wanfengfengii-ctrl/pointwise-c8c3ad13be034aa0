from dataclasses import dataclass

from source.frames import SourceFrame, read_source_frames
from source.program import Program


@dataclass(frozen=True)
class DelayWindow:
    due: tuple[SourceFrame, ...]
    upcoming: tuple[tuple[int, SourceFrame], ...]


def earliest_play_tick(frame: SourceFrame, program: Program):
    return frame.received_tick + program.delay


def read_delay_window(db, program, tick):
    due = []
    upcoming = []
    for frame in read_source_frames(db, program.program_id):
        ready_at = earliest_play_tick(frame, program)
        if ready_at <= tick:
            due.append(frame)
        else:
            upcoming.append((ready_at, frame))
    return DelayWindow(tuple(due), tuple(upcoming))
