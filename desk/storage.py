"""Persistent SQLite store for the credit desk (independent from the radio)."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


REGISTRATION_SCHEMA = '''
CREATE TABLE IF NOT EXISTS credit_registrations (
    program_id TEXT PRIMARY KEY,
    source_sequence INTEGER NOT NULL CHECK (source_sequence > 0),
    credit TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'active')),
    qualification_delivery TEXT,
    qualification_tick INTEGER,
    cut_pending_id TEXT,
    bind_synced INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
'''

CHANGE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS credit_changes (
    program_id TEXT NOT NULL,
    change_id TEXT NOT NULL,
    credit TEXT NOT NULL,
    source_sequence INTEGER NOT NULL CHECK (source_sequence > 0),
    status TEXT NOT NULL CHECK (status IN
        ('pending', 'changed', 'rejected_played', 'rejected_omitted')),
    receipt TEXT,
    sync_state TEXT NOT NULL DEFAULT 'none',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (program_id, change_id)
);
CREATE INDEX IF NOT EXISTS credit_changes_program
    ON credit_changes(program_id);
'''

SCHEMAS = (REGISTRATION_SCHEMA, CHANGE_SCHEMA)


class DeskWorkspace:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.database = self.directory / 'desk.sqlite3'

    def connect(self):
        db = sqlite3.connect(self.database, isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    def initialize(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript('BEGIN IMMEDIATE;\n' + '\n'.join(SCHEMAS) + '\nCOMMIT;')
        return self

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
