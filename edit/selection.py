from dataclasses import dataclass

from source.preview import preview_source
from source.ranges import SourceRange


@dataclass(frozen=True)
class CutSelection:
    program_id: str
    interval: SourceRange


def select_cut_frames(db, program_id, interval):
    preview_source(db, program_id, interval)
    return CutSelection(program_id, interval)
