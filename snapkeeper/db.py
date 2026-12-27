"""The local catalog: rules, drives, snapshots, run history, and which
version of every file is on which drive, so it can all be searched while the
drives are in a drawer."""
import contextlib
import os
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE rules (path TEXT PRIMARY KEY COLLATE NOCASE, state TEXT NOT NULL,
    since TEXT);                -- when it was decided
CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE watched (path TEXT PRIMARY KEY COLLATE NOCASE);
CREATE TABLE drives (
    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    repo_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','retired')),
    all_folders INTEGER NOT NULL DEFAULT 1,
    total INTEGER, free INTEGER, last_seen TEXT,
    last_seq INTEGER NOT NULL DEFAULT 0);
CREATE TABLE drive_folders (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    path TEXT NOT NULL COLLATE NOCASE, PRIMARY KEY (drive_id, path));
-- seq numbers a drive's snapshots in time order; NULL until its files are indexed
CREATE TABLE snapshots (
    id TEXT PRIMARY KEY,
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    time TEXT NOT NULL, epoch REAL NOT NULL, seq INTEGER,
    complete INTEGER,           -- NULL: unknown (found on a drive)
    files INTEGER, bytes INTEGER, added INTEGER);
CREATE INDEX snapshots_drive ON snapshots(drive_id, seq);
CREATE TABLE snapshot_folders (
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    path TEXT NOT NULL COLLATE NOCASE,
    files INTEGER NOT NULL, bytes INTEGER NOT NULL,
    added INTEGER,              -- space used on the drive; NULL: unknown
    PRIMARY KEY (snapshot_id, path));
-- one row per distinct version of a file, valid for snapshots first..last
CREATE TABLE versions (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    path TEXT NOT NULL COLLATE NOCASE, size INTEGER NOT NULL, mtime TEXT NOT NULL,
    first INTEGER NOT NULL, last INTEGER NOT NULL,
    added INTEGER,              -- space this version took; NULL: unknown
    PRIMARY KEY (drive_id, path, first)) WITHOUT ROWID;
CREATE TABLE runs (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, drive_id TEXT,
    started TEXT NOT NULL, finished TEXT, status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '', snapshot_id TEXT);
CREATE TABLE run_problems (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    item TEXT NOT NULL, message TEXT NOT NULL);
"""
VERSION = 2
UPGRADES = {    # from version: statements
    1: """
ALTER TABLE rules ADD COLUMN since TEXT;
UPDATE rules SET since=strftime('%Y-%m-%dT%H:%M:%S+00:00','now');
CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""}


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(self.path, check_same_thread=False,
                                   isolation_level=None, timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.execute("PRAGMA journal_mode=WAL")
        have = self.con.execute("PRAGMA user_version").fetchone()[0]
        if have == 0:
            self.con.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version={VERSION}; COMMIT;")
        while have in UPGRADES:
            # Keep the old catalog beside the new one, in case.
            self.copy_to(self.path.with_name(f"catalog-v{have}.db"))
            try:
                self.con.executescript(f"BEGIN; {UPGRADES[have]} PRAGMA user_version={have + 1}; COMMIT;")
            except BaseException:
                if self.con.in_transaction:
                    self.con.execute("ROLLBACK")
                self.con.close()
                raise
            have += 1
        if have not in (0, VERSION):
            self.con.close()
            raise RuntimeError(f"{path} is catalog version {have}; expected {VERSION}")

    def close(self):
        self.con.close()

    @contextlib.contextmanager
    def transaction(self):
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self.con
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

    def all(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def one(self, sql, *args):
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def do(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args)

    def copy_to(self, path):
        """Write a consistent copy, replacing any old one only once complete."""
        path = Path(path)
        tmp = path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        out = sqlite3.connect(tmp)
        try:
            with self.lock:
                self.con.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")
        finally:
            out.close()
        os.replace(tmp, path)
