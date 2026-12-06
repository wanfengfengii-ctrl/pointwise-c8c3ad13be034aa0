from dataclasses import dataclass

from source.storage import ServiceError, integer


@dataclass(frozen=True)
class SourceRange:
    start: int
    stop: int

    def contains(self, source_sequence):
        return self.start <= source_sequence < self.stop

    def length(self):
        return self.stop - self.start


def parse_source_range(start, stop):
    integer(start, 'start', minimum=1)
    integer(stop, 'stop', minimum=1)
    if start >= stop:
        raise ServiceError(400, 'invalid_range', 'start must be less than stop')
    return SourceRange(start, stop)
