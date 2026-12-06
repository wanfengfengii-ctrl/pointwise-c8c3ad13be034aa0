from collections.abc import Iterable

from source.frames import SourceFrame


def build_pending_sequence(frames: Iterable[SourceFrame], aired, omitted):
    excluded = aired | omitted
    eligible = (frame for frame in frames if frame.source_sequence not in excluded)
    return tuple(sorted(eligible, key=lambda frame: frame.source_sequence))
