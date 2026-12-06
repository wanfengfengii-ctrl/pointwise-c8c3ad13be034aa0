from dataclasses import dataclass

from buffer.pending import build_pending_sequence
from buffer.window import read_delay_window
from source.frames import SourceFrame


@dataclass(frozen=True)
class Readiness:
    candidate: SourceFrame | None
    next_due_tick: int | None


def assess_readiness(db, program, tick, aired, omitted):
    window = read_delay_window(db, program, tick)
    pending = build_pending_sequence(window.due, aired, omitted)
    if pending:
        return Readiness(pending[0], None)
    excluded = aired | omitted
    next_due = min(
        (due_tick for due_tick, frame in window.upcoming if frame.source_sequence not in excluded),
        default=None,
    )
    return Readiness(None, next_due)
