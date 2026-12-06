import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


MAX_INTEGER = (1 << 63) - 1
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')


class ServiceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def identifier(value, name):
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ServiceError(400, 'invalid_identifier', f'{name} must be an identifier')
    return value


def integer(value, name, minimum=0, maximum=MAX_INTEGER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ServiceError(400, 'invalid_integer', f'{name} must be an integer from {minimum} to {maximum}')
    return value


class Workspace:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.database = self.directory / 'radio.sqlite3'

    def connect(self):
        db = sqlite3.connect(self.database, isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    def initialize(self, schemas):
        self.directory.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript('BEGIN IMMEDIATE;\n' + '\n'.join(schemas) + '\nCOMMIT;')

    @contextmanager
    def transaction(self, *, write=False):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
