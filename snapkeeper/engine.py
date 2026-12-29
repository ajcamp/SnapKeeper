"""The backup engine. No user interface here: the window, the tray icon and
the scheduler all call this."""
import contextlib
import hashlib
import ntpath
import os
import random
import shutil
import socket
import tarfile
import tempfile
import threading
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import drives, replace
from .db import Database
from .drives import DriveError
from .paths import (escape_pattern, escape_pattern_file, from_restic, is_within,
                    key, norm, to_restic)
from .helper import Unavailable
from .restic import INCOMPLETE, Restic, ResticError, Stopped
from .rules import EXCLUDE, INCLUDE, ONLINE_ONLY, UNDECIDED, Rules

GB = 1 << 30

# How a run ended
OK = "ok"
PARTIAL = "incomplete"          # finished, but some files had problems
FAILED = "failed"
FULL = "drive_full"
UNPLUGGED = "drive_missing"
CANCELLED = "cancelled"
INTERRUPTED = "interrupted"     # the app or PC died part way through

# Replacing a file that belongs to another account: Windows lets us write its
# contents, but not change its owner or permissions.
OWNERSHIP = "restoring security descriptor"

CatalogFile = namedtuple("CatalogFile", "path size mtime")


class EngineError(Exception):
    """Something the user has to sort out; the text is fit to show them."""


@dataclass
class Outcome:
    run_id: int
    status: str = OK
    message: str = ""
    problems: list = field(default_factory=list)    # [(item, message)]
    snapshot_id: str = None
    kept: int = 0           # restored, but with the permissions already there
    saved: str = None       # the folder with what a restore replaced


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _long(path):
    """Allow paths over 260 characters."""
    path = str(path)
    return path if path.startswith("\\\\") else "\\\\?\\" + ntpath.abspath(path)


def _under(folder):
    """SQL bounds for paths strictly below folder (']' follows '\\')."""
    base = norm(folder).rstrip("\\")
    return base + "\\", base + "]"


def _like(text):
    """An SQL LIKE pattern for anything containing text."""
    for ch in "\\%_":
        text = text.replace(ch, "\\" + ch)
    return f"%{text}%"


class Engine:
    """One Engine per data folder. Long operations take an exclusive lock."""

    def __init__(self, data_dir, volumes=None, make_restic=Restic, helper=None):
        self.data_dir = Path(data_dir)
        self.db = Database(self.data_dir / "catalog.db")
        self.volumes = volumes or drives.Volumes()
        self.make_restic = make_restic
        self.helper = helper        # reads open files, if it is installed
        self._busy = threading.Lock()
        self.db.do("UPDATE runs SET status=?, finished=?, message=? WHERE status='running'",
                   INTERRUPTED, _now(), "SnapKeeper or the PC stopped during this run")

    def close(self):
        self.db.close()

    def setting(self, name, default=None):
        row = self.db.one("SELECT value FROM settings WHERE name=?", name)
        return row["value"] if row else default

    def set_setting(self, name, value):
        self.db.do("INSERT OR REPLACE INTO settings VALUES (?,?)", name, value)

    # ---- folder rules ------------------------------------------------------

    def rules(self):
        return Rules({r["path"]: r["state"] for r in self.db.all("SELECT * FROM rules")})

    def set_rule(self, path, state):
        """Include, exclude, or (UNDECIDED) forget what was decided."""
        path = norm(path)
        if state == UNDECIDED:
            self.db.do("DELETE FROM rules WHERE path=?", path)
        elif state in (INCLUDE, EXCLUDE):
            self.db.do("INSERT INTO rules VALUES (?,?,?) ON CONFLICT(path) DO UPDATE "
                       "SET state=excluded.state, since=excluded.since "
                       "WHERE state<>excluded.state", path, state, _now())
        else:
            raise ValueError(state)

    def set_rule_throughout(self, path, state):
        """Include or exclude path and everything in it, replacing any
        decisions made further down."""
        if state not in (INCLUDE, EXCLUDE):
            raise ValueError(state)
        below = [r["path"] for r in self.db.all("SELECT path FROM rules")
                 if is_within(r["path"], path) and key(r["path"]) != key(path)]
        with self.db.transaction() as con:
            con.executemany("DELETE FROM rules WHERE path=?", [(p,) for p in below])
            self.set_rule(path, state)

    def watch(self, path):
        """Report undecided folders that appear directly inside path."""
        self.db.do("INSERT OR IGNORE INTO watched VALUES (?)", norm(path))

    def undecided(self):
        return self.rules().undecided([r["path"] for r in self.db.all("SELECT path FROM watched")])

    # ---- drives ------------------------------------------------------------

    def connected(self):
        """({drive id: root}, [problems]) for drives plugged in now."""
        return drives.connected(self.volumes)

    def new_volumes(self):
        """Plugged-in volumes the catalog doesn't know: [(root, total, free,
        name if it is already a SnapKeeper drive, else None)]"""
        known = {r["id"] for r in self.db.all("SELECT id FROM drives")}
        found = []
        for root in self.volumes.roots():
            try:
                marker = drives.read_marker(root)
                if not marker or marker["id"] not in known:
                    found.append((root, *self.volumes.usage(root),
                                  marker["name"] if marker else None))
            except (DriveError, OSError):
                continue
        return found

    def drives(self):
        return self.db.all("SELECT * FROM drives ORDER BY status, name")

    def drive(self, drive_id):
        row = self.db.one("SELECT * FROM drives WHERE id=?", drive_id)
        if not row:
            raise EngineError("That drive isn't in the catalog.")
        return row

    def add_drive(self, root, name, inside=""):
        """Set up a new backup drive. Existing files on it are left alone.
        inside: a top folder to keep the backups in, made if need be."""
        name = name.strip()
        if not name:
            raise EngineError("Give the drive a name.")
        if self.db.one("SELECT 1 FROM drives WHERE name=?", name):
            raise EngineError(f"There is already a drive called {name}.")
        folder = drives.new_home(root, inside)
        if drives.read_marker(root):
            raise EngineError(f"{root} is already a SnapKeeper drive.")
        if folder.exists() and any(folder.iterdir()):
            raise EngineError(f"{folder} already exists and isn't empty.")
        with self._exclusive():
            folder.mkdir(parents=True, exist_ok=True)
            repo_id = self.make_restic(folder / "repo").init()
            marker = drives.write_marker(folder, name, repo_id)
            self.db.do("INSERT INTO drives (id,name,repo_id) VALUES (?,?,?)",
                       marker["id"], name, repo_id)
            self._note_usage(marker["id"], root)
        return marker["id"]

    def adopt_drive(self, root):
        """Take on a SnapKeeper drive this catalog doesn't know, for instance
        after the laptop was replaced. Rebuilds its snapshot and file lists."""
        marker = drives.read_marker(root)
        if not marker:
            raise EngineError(f"{root} isn't a SnapKeeper drive.")
        if self.db.one("SELECT 1 FROM drives WHERE id=?", marker["id"]):
            raise EngineError(f"{marker['name']} is already in the catalog.")
        with self._exclusive():
            restic = self._repo(root, marker["repo_id"])
            name, n = marker["name"], 2
            while self.db.one("SELECT 1 FROM drives WHERE name=?", name):
                name, n = f"{marker['name']} ({n})", n + 1
            # Keep to the folders it already holds; it may be a small drive.
            self.db.do("INSERT INTO drives (id,name,repo_id,status,all_folders) "
                       "VALUES (?,?,?,?,0)", marker["id"], name, marker["repo_id"],
                       "retired" if marker["status"] == "retired" else "active")
            newest = max(restic.snapshots(), key=lambda s: datetime.fromisoformat(s["time"]),
                         default=None)
            for path in newest["paths"] if newest else ():
                self.db.do("INSERT OR IGNORE INTO drive_folders VALUES (?,?)",
                           marker["id"], norm(path))
            self._sync(marker["id"], restic)
            self._note_usage(marker["id"], root)
        return marker["id"]

    def retire_drive(self, drive_id):
        """Make a drive permanent: never written to again, still restorable."""
        row = self.drive(drive_id)
        root = self._locate(row)
        drives.write_marker(drives.home(root), row["name"], row["repo_id"], drive_id, "retired")
        self.db.do("UPDATE drives SET status='retired' WHERE id=?", drive_id)

    def forget_drive(self, drive_id):
        """Take a drive off the list, with its snapshot and file lists. The
        drive itself isn't touched, so it can be adopted again later."""
        self.drive(drive_id)
        with self._exclusive():
            self.db.do("DELETE FROM drives WHERE id=?", drive_id)

    def set_drive_folders(self, drive_id, folders):
        """Choose what goes on a drive. None means every included folder."""
        self.drive(drive_id)
        if folders is not None:
            allowed = {key(r) for r in self.rules().top_roots()}
            bad = [f for f in folders if key(f) not in allowed]
            if bad:
                raise EngineError(f"Not an included folder: {', '.join(bad)}")
        with self.db.transaction() as con:
            con.execute("UPDATE drives SET all_folders=? WHERE id=?",
                        (folders is None, drive_id))
            con.execute("DELETE FROM drive_folders WHERE drive_id=?", (drive_id,))
            con.executemany("INSERT OR IGNORE INTO drive_folders VALUES (?,?)",
                            [(drive_id, norm(f)) for f in folders or ()])

    def drive_folders(self, drive_id):
        """The folders the next backup to this drive will cover."""
        roots = self.rules().top_roots()
        if self.drive(drive_id)["all_folders"]:
            return roots
        chosen = {key(r["path"]) for r in self.db.all(
            "SELECT path FROM drive_folders WHERE drive_id=?", drive_id)}
        return [r for r in roots if key(r) in chosen]

    def uncovered(self):
        """Included folders that no active drive is set to receive."""
        covered = {key(f) for d in self.db.all("SELECT id FROM drives WHERE status='active'")
                   for f in self.drive_folders(d["id"])}
        return [r for r in self.rules().top_roots() if key(r) not in covered]

    def reserve(self, total):
        """Space kept free on a drive: restic needs room to clean up."""
        return min(total // 20, 10 * GB)

    # ---- backup ------------------------------------------------------------

    def backup(self, drive_id, progress=None, cancel=None):
        """Back up to one drive."""
        with self._exclusive(), self._run("backup", drive_id) as out:
            row = self.drive(drive_id)
            if row["status"] == "retired":
                raise EngineError(f"{row['name']} is retired, so it is never written to.")
            wanted, rules = self.drive_folders(drive_id), self.rules()
            if not wanted:
                raise EngineError(f"No folders are chosen for {row['name']}.")
            root = self._locate(row)
            restic = self._repo(root, row["repo_id"])
            sources = [f for f in wanted if os.path.isdir(_long(f))]
            out.problems += [(f, "This folder no longer exists") for f in wanted
                             if f not in sources]
            if not sources:
                raise EngineError("None of the chosen folders exist any more.")
            restic.unlock_stale()
            # For the progress report: room left, and whether everything is new.
            extra = {"first": not self.db.one(
                "SELECT 1 FROM snapshots WHERE drive_id=?", drive_id)}

            def stop_check():
                if cancel is not None and cancel.is_set():
                    return CANCELLED
                try:
                    total, free = self.volumes.usage(root)
                except OSError:
                    return UNPLUGGED
                extra["room"] = max(0, free - self.reserve(total))
                return FULL if free < self.reserve(total) else None

            reason = stop_check()
            if reason:
                raise Stopped(reason)

            added, summary = {}, {}

            def message(msg):
                kind = msg.get("message_type")
                if kind == "verbose_status":
                    size = msg.get("data_size_in_repo")
                    if size and msg["action"] in ("new", "modified"):
                        added[from_restic(msg["item"])] = size
                elif kind == "summary":
                    summary.update(msg)
                elif kind == "status" and progress:
                    progress({**msg, **extra})

            patterns = rules.exclude_patterns(sources)
            own = norm(drives.home(Path(root).absolute()))
            patterns.append(escape_pattern_file(own))   # never back up the backup
            host, result = socket.gethostname(), None
            if self.helper and self.helper.installed():
                try:
                    result = self.helper.backup(restic.repo, host, sources, patterns, message,
                                                stop_check, ok=(0, INCOMPLETE))
                except Unavailable as exc:
                    out.message = f"Backed up without the helper for open files: {exc}"
            with tempfile.TemporaryDirectory(dir=self.data_dir) as tmp:
                inc, exc = Path(tmp, "include.txt"), Path(tmp, "exclude.txt")
                inc.write_text("\n".join(sources) + "\n", "utf-8")
                exc.write_text("\n".join(patterns) + "\n", "utf-8")
                args = ["backup", "--verbose=2", "--exclude-cloud-files",
                        "--host", host, "--group-by", "host",
                        "--files-from-verbatim", inc, "--iexclude-file", exc]
                if result is None:
                    result = restic.run(*args, on_message=message, stop_check=stop_check,
                                        ok=(0, INCOMPLETE))
            out.problems += result.errors
            out.snapshot_id = summary.get("snapshot_id")
            if not out.snapshot_id:
                raise EngineError("restic finished without making a snapshot.")
            if result.code == INCOMPLETE and not result.errors:
                out.problems.append(("", "Some files could not be read"))
            complete = result.code == 0 and not out.problems
            self._sync(drive_id, restic, {out.snapshot_id: (complete, added)})
            if not complete:
                out.status = PARTIAL
                out.message = f"{len(out.problems)} problem(s); everything else was backed up"
        # After the run is recorded, so the copy on the drive includes it.
        if out.snapshot_id:
            try:
                self._note_usage(drive_id, root)
                self.db.copy_to(drives.home(root) / "catalog.db")
            except OSError as exc:
                self._add_problem(out, "catalog.db", f"Couldn't copy the catalog to the drive: {exc}")
        return out

    def sync_drive(self, drive_id):
        """Bring the catalog into line with what is really on the drive."""
        with self._exclusive():
            row = self.drive(drive_id)
            root = self._locate(row)
            self._sync(drive_id, self._repo(root, row["repo_id"]))
            self._note_usage(drive_id, root)

    def _sync(self, drive_id, restic, own=None):
        """own: {snapshot id: (complete, {file: bytes added})} for snapshots
        just made here, which we know more about than the repository does."""
        own = own or {}
        listed = {s["id"]: s for s in restic.snapshots()}
        known = {r["id"]: r for r in self.db.all(
            "SELECT * FROM snapshots WHERE drive_id=?", drive_id)}
        with self.db.transaction() as con:
            con.executemany("DELETE FROM snapshots WHERE id=?",
                            [(i,) for i in known if i not in listed])
            if known.keys() - listed.keys():
                con.execute("DELETE FROM versions WHERE drive_id=? AND NOT EXISTS (SELECT 1 "
                            "FROM snapshots s WHERE s.drive_id=versions.drive_id AND s.seq "
                            "BETWEEN versions.first AND versions.last)", (drive_id,))
            for sid, snap in listed.items():
                if sid not in known:
                    s = snap.get("summary") or {}
                    con.execute(
                        "INSERT INTO snapshots (id,drive_id,time,epoch,complete,files,bytes,added)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (sid, drive_id, snap["time"],
                         datetime.fromisoformat(snap["time"]).timestamp(),
                         own[sid][0] if sid in own else None,
                         s.get("total_files_processed"), s.get("total_bytes_processed"),
                         s.get("data_added_packed")))
            # Versions are recorded as runs of consecutive snapshots, so if one
            # turns up older than those already indexed, start that drive over.
            oldest_new = con.execute("SELECT min(epoch) FROM snapshots WHERE drive_id=? "
                                     "AND seq IS NULL", (drive_id,)).fetchone()[0]
            newest_old = con.execute("SELECT max(epoch) FROM snapshots WHERE drive_id=? "
                                     "AND seq IS NOT NULL", (drive_id,)).fetchone()[0]
            if oldest_new is not None and newest_old is not None and oldest_new < newest_old:
                con.execute("DELETE FROM versions WHERE drive_id=?", (drive_id,))
                con.execute("UPDATE snapshots SET seq=NULL WHERE drive_id=?", (drive_id,))
                con.execute("UPDATE drives SET last_seq=0 WHERE id=?", (drive_id,))
        for row in self.db.all("SELECT id FROM snapshots WHERE drive_id=? AND seq IS NULL "
                               "ORDER BY epoch, id", drive_id):
            self._index(drive_id, restic, listed[row["id"]], own.get(row["id"]))

    def _index(self, drive_id, restic, snap, own):
        """Record every file in a snapshot, and its per-folder totals."""
        roots = [norm(p) for p in snap["paths"]]
        totals = {r: [0, 0, 0] for r in roots}
        files = []

        def root_of(path):
            return next((r for r in roots if is_within(path, r)), None)

        def on_file(path, size, mtime):
            path = from_restic(path)
            files.append((path, size, mtime))
            root = root_of(path)
            if root:
                totals[root][0] += 1
                totals[root][1] += size

        restic.files(snap["id"], on_file)
        added = own[1] if own else {}
        for path, size in added.items():
            root = root_of(path)
            if root:
                totals[root][2] += size

        with self.db.transaction() as con:
            prev = con.execute("SELECT last_seq FROM drives WHERE id=?", (drive_id,)).fetchone()[0]
            seq = prev + 1
            con.execute("DROP TABLE IF EXISTS temp.now")
            con.execute("CREATE TEMP TABLE now (path TEXT PRIMARY KEY COLLATE NOCASE, "
                        "size INTEGER, mtime TEXT, added INTEGER) WITHOUT ROWID")
            con.executemany("INSERT OR REPLACE INTO now VALUES (?,?,?,?)",
                            ((*f, added.get(f[0], 0) if own else None) for f in files))
            con.execute("UPDATE versions SET last=? WHERE drive_id=? AND last=? AND EXISTS "
                        "(SELECT 1 FROM now n WHERE n.path=versions.path "
                        "AND n.size=versions.size AND n.mtime=versions.mtime)",
                        (seq, drive_id, prev))
            con.execute("INSERT INTO versions SELECT ?,path,size,mtime,?,?,added FROM now n "
                        "WHERE NOT EXISTS (SELECT 1 FROM versions v WHERE v.drive_id=? "
                        "AND v.path=n.path AND v.last=?)", (drive_id, seq, seq, drive_id, seq))
            con.execute("DROP TABLE now")
            con.executemany(
                "INSERT OR REPLACE INTO snapshot_folders VALUES (?,?,?,?,?)",
                [(snap["id"], r, n, size, add if own else None)
                 for r, (n, size, add) in totals.items()])
            con.execute("UPDATE snapshots SET seq=? WHERE id=?", (seq, snap["id"]))
            con.execute("UPDATE drives SET last_seq=? WHERE id=?", (seq, drive_id))

    # ---- searching the catalog (works with every drive unplugged) ----------

    def snapshots(self, drive_id=None):
        """Newest first."""
        return self.db.all(
            "SELECT s.*, d.name AS drive_name, d.status AS drive_status FROM snapshots s "
            "JOIN drives d ON d.id=s.drive_id WHERE ?1 IS NULL OR s.drive_id=?1 "
            "ORDER BY s.epoch DESC", drive_id)

    def folder_sizes(self, snapshot_id):
        return self.db.all("SELECT * FROM snapshot_folders WHERE snapshot_id=? ORDER BY path",
                           snapshot_id)

    def snapshots_with(self, text):
        """Ids of the snapshots that have a path containing text."""
        spans = {}
        for r in self.db.all("SELECT DISTINCT drive_id, first, last FROM versions "
                             "WHERE path LIKE ? ESCAPE '\\'", _like(text)):
            spans.setdefault(r["drive_id"], []).append((r["first"], r["last"]))
        return {s["id"] for s in self.snapshots() if s["seq"] is not None
                and any(a <= s["seq"] <= b for a, b in spans.get(s["drive_id"], ()))}

    def search(self, text, snapshot_id, limit=500):
        """The files in a snapshot whose path contains text."""
        snap = self._snapshot(snapshot_id)
        return [CatalogFile(*r) for r in self.db.all(
            "SELECT path, size, mtime FROM versions WHERE path LIKE ? ESCAPE '\\' AND drive_id=? "
            "AND ? BETWEEN first AND last ORDER BY path LIMIT ?",
            _like(text), snap["drive_id"], snap["seq"], limit)]

    def versions(self, path):
        """Every backed-up version of a file, newest first: which drive has it,
        and the newest snapshot there to restore it from."""
        return self.db.all(
            "SELECT v.path, v.size, v.mtime, d.id AS drive_id, d.name AS drive_name, "
            "s.id AS snapshot_id, max(s.epoch) AS epoch, s.time FROM versions v "
            "JOIN drives d ON d.id=v.drive_id JOIN snapshots s ON s.drive_id=v.drive_id "
            "AND s.seq BETWEEN v.first AND v.last WHERE v.path=? "
            "GROUP BY v.drive_id, v.first ORDER BY epoch DESC", norm(path))

    def children(self, snapshot_id, path=None):
        """[(full path, is_folder, size, mtime)] of what a snapshot has directly
        inside path; folders have no size or mtime. None gives the drive
        letters. Hops from one child to the next, skipping what's deeper."""
        snap = self._snapshot(snapshot_id)
        found = {}
        low, high = _under(path) if path else ("", "\U0010ffff")
        at, op = low, ">="
        while True:
            row = self.db.one(
                f"SELECT path, size, mtime FROM versions WHERE drive_id=? AND path{op}? AND path<? "
                "AND ? BETWEEN first AND last ORDER BY path LIMIT 1",
                snap["drive_id"], at, high, snap["seq"])
            if not row:
                break
            full = row["path"]
            name, below, _ = full[len(low):].partition("\\")
            child = full[:len(low)] + name
            if below:
                found.setdefault(child.lower() + "\\",
                                 (child if path else child + "\\", True, None, None))
                at, op = child + "]", ">="
            else:
                found[child.lower()] = child, False, row["size"], row["mtime"]
                at, op = full, ">"
        return sorted(found.values(), key=lambda c: (not c[1], c[0].lower()))

    def folder_stats(self, path):
        """What the backups hold for a folder: dict with time, drive_name,
        bytes and added from its newest snapshot, and stored, the space all its
        versions take on all drives. None if it was never backed up."""
        low, high = _under(path)
        best, stored = None, 0
        for d in self.db.all("SELECT id, name FROM drives"):
            seq, used = self.db.one("SELECT max(last), sum(added) FROM versions WHERE "
                                    "drive_id=? AND path>=? AND path<?", d["id"], low, high)
            if seq is None:
                continue
            stored += used or 0
            snap = self.db.one("SELECT * FROM snapshots WHERE drive_id=? AND seq<=? "
                               "ORDER BY seq DESC LIMIT 1", d["id"], seq)
            if snap and (best is None or snap["epoch"] > best[0]["epoch"]):
                best = snap, d
        if not best:
            return None
        snap, d = best
        size, added = self.db.one(
            "SELECT sum(size), sum(CASE WHEN first=?1 THEN added ELSE 0 END) FROM versions "
            "WHERE drive_id=?2 AND ?1 BETWEEN first AND last AND path>=?3 AND path<?4",
            snap["seq"], d["id"], low, high)
        return {"time": snap["time"], "drive_name": d["name"], "bytes": size or 0,
                "added": added, "stored": stored}

    def runs(self, limit=200):
        return self.db.all("SELECT r.*, d.name AS drive_name, (SELECT count(*) FROM run_problems p "
                           "WHERE p.run_id=r.id) AS problems FROM runs r LEFT JOIN drives d "
                           "ON d.id=r.drive_id ORDER BY r.id DESC LIMIT ?", limit)

    def run_problems(self, run_id):
        return self.db.all("SELECT item, message FROM run_problems WHERE run_id=?", run_id)

    def last_good(self, drive_id):
        """When this drive last had a backup with no problems, or None."""
        return self.db.one("SELECT max(finished) FROM runs WHERE kind='backup' AND status='ok' "
                           "AND drive_id=?", drive_id)[0]

    def files_in(self, snapshot_id, path=None):
        """The files at or below path in a snapshot, or all of them."""
        snap = self._snapshot(snapshot_id)
        if path is None:
            return [CatalogFile(*r) for r in self.db.all(
                "SELECT path,size,mtime FROM versions WHERE drive_id=? AND ? BETWEEN first AND last",
                snap["drive_id"], snap["seq"])]
        low, high = _under(path)
        rows = self.db.all(
            "SELECT path,size,mtime FROM versions WHERE drive_id=? AND ? BETWEEN first AND last "
            "AND (path=? OR (path>=? AND path<?)) ORDER BY path",
            snap["drive_id"], snap["seq"], norm(path), low, high)
        return [CatalogFile(*r) for r in rows]

    # ---- restore -----------------------------------------------------------

    def _restore_jobs(self, snapshot_id, paths, target=None):
        """[(path, parent, name, folder to restore into, its files)]"""
        paths = list(dict.fromkeys(map(norm, paths)))
        paths = [p for p in paths       # drop anything inside another choice
                 if not any(key(p) != key(q) and is_within(p, q) for q in paths)]
        called = [ntpath.basename(p).lower() for p in paths]
        jobs = []
        for path in paths:
            if ntpath.dirname(path) == path:
                raise EngineError(f"Choose folders inside {path}, not the whole drive.")
            expected = self.files_in(snapshot_id, path)
            if not expected:
                raise EngineError(f"{path} isn't in that snapshot, or has no files in it.")
            path = expected[0].path[:len(path)]     # as spelled in the backup
            parent, name = ntpath.split(path)
            into = norm(target) if target else parent
            if target and called.count(name.lower()) > 1:
                # Same name from different folders: keep them apart.
                into = ntpath.join(into, parent.replace(":", "", 1))
            jobs.append((path, parent, name, into, expected))
        if not jobs:
            raise EngineError("Nothing was chosen to restore.")
        return jobs

    def plan_restore(self, snapshot_id, paths, cancel=None):
        """Work out what restoring to the original place would replace: a
        replace.Plan. Changes nothing. restic compares the contents, so this
        doesn't depend on dates."""
        with self._exclusive():
            row = self.drive(self._snapshot(snapshot_id)["drive_id"])
            root = self._locate(row)
            return self._plan(self._repo(root, row["repo_id"]), snapshot_id,
                              self._restore_jobs(snapshot_id, paths), self._stop_check(root, cancel))

    def _plan(self, restic, snapshot_id, jobs, stop_check):
        plan = replace.Plan()
        for path, parent, name, into, expected in jobs:
            files = {key(f.path): f for f in expected}

            def look(msg):
                if msg.get("message_type") != "verbose_status" or not msg.get("item"):
                    return
                dest = ntpath.join(into, msg["item"].lstrip("\\"))
                now = plan.stamps[dest] = replace.stamp(dest)
                # A folder is only ever added to. Anything else is in the way.
                if now and now.kind != replace.FOLDER and msg["action"] != "unchanged":
                    plan.replaced.append(self._replaced(dest, now, files.get(key(dest))))
            problems = restic.run(
                "restore", f"{snapshot_id}:{to_restic(parent)}", "--target", into,
                "--include", "/" + escape_pattern(name), "--overwrite", "always",
                "--dry-run", "-vv", on_message=look, stop_check=stop_check).errors
            if problems:
                raise EngineError(f"Couldn't work out what would be replaced: {problems[0][1]}")
            missed = [p for p in files if p not in {key(d) for d in plan.stamps}]
            if missed:      # never go ahead on half a list
                raise EngineError(f"Couldn't work out what would be replaced: {missed[0]}")
        return plan

    def _replaced(self, path, now, old):
        mtime = now.mtime_ns / 1e9
        newer = unsaved = False
        if now.kind == replace.FILE:
            newer = bool(old) and mtime > datetime.fromisoformat(old.mtime).timestamp() + 1

            def same(v):
                return v["size"] == now.size and abs(
                    datetime.fromisoformat(v["mtime"]).timestamp() - mtime) < 2
            # The contents differ from old, even if the size and date don't.
            unsaved = not any(same(v) for v in self.versions(path)) or bool(old) and same(old._asdict())
        return replace.Replaced(path, now.kind, now.size, mtime, old and old.size,
                                old and old.mtime, newer, unsaved)

    def restore(self, snapshot_id, paths, target=None, save_to=None, plan=None,
                progress=None, cancel=None):
        """Restore files or folders into target, or to where they came from if
        target is None. Refuses to touch anything that already exists, unless
        save_to is given: a folder to copy it to before it is replaced. plan is
        what plan_restore() said, if it was asked. Every file is checked
        afterwards."""
        snap = self._snapshot(snapshot_id)
        with self._exclusive(), self._run("restore", snap["drive_id"]) as out:
            out.snapshot_id = snapshot_id
            row = self.drive(snap["drive_id"])
            jobs = self._restore_jobs(snapshot_id, paths, target)
            overwrite = save_to is not None
            for path, parent, name, into, expected in jobs:
                dest = ntpath.join(into, name)
                if not overwrite and os.path.lexists(_long(dest)):
                    raise EngineError(f"{dest} already exists.")
            need = sum(f.size for job in jobs for f in job[4])
            place = jobs[0][3]
            while not os.path.exists(place) and ntpath.dirname(place) != place:
                place = ntpath.dirname(place)
            free = shutil.disk_usage(place).free
            if need > free:
                raise EngineError(f"This needs {need / GB:.1f} GB, but only "
                                  f"{free / GB:.1f} GB is free there.")
            restic = self._repo(self._locate(row), row["repo_id"])

            def stop_check():
                return CANCELLED if cancel is not None and cancel.is_set() else None

            if overwrite:
                plan = plan or self._plan(restic, snapshot_id, jobs, stop_check)
                if self._save_first(plan, norm(save_to), place, need, stop_check):
                    out.saved = norm(save_to)
            count = done = 0

            def overall(msg):       # restic reports on one item at a time
                moved = done + (msg.get("bytes_restored") or 0)
                progress({"total_bytes": need, "bytes_restored": moved,
                          "percent_done": moved / need if need else 1})
            for path, parent, name, into, expected in jobs:
                problems, kept = self._restore_one(
                    restic, snapshot_id, parent, name, into, expected, overwrite,
                    progress and overall, stop_check)
                out.problems += problems
                out.kept += kept
                count += len(expected)
                done += sum(f.size for f in expected)
            out.message = f"{count} file(s) checked"
            if out.kept:
                out.message += (f". {out.kept} of them belong to another Windows account, so "
                                "they kept their current permissions; the contents are correct")
            if out.problems:
                out.status = PARTIAL
                out.message += f", {len(out.problems)} problem(s)"
        return out

    @staticmethod
    def _save_first(plan, folder, place, need, stop_check):
        """Copy everything that is about to be replaced into folder. True if
        there was anything. If any of it can't be copied, nothing is replaced."""
        try:
            items = replace.to_save(plan)
            if not items:
                return False
            size = sum(now.size for _, now in items)
            os.makedirs(_long(folder), exist_ok=True)
            free = shutil.disk_usage(folder).free
            if ntpath.splitdrive(folder)[0].lower() == ntpath.splitdrive(place)[0].lower():
                free -= need
            if size > free:
                raise EngineError(f"Nothing was replaced: there isn't room in {folder} to save "
                                  f"the {size / GB:.1f} GB that would be replaced.")
        except OSError as exc:
            raise EngineError(f"Nothing was replaced: couldn't save what's there now: {exc}") from exc
        for path, _ in items:
            if stop_check():
                raise Stopped(stop_check())
            try:
                replace.save(path, folder)
            except OSError as exc:
                raise EngineError(f"Nothing was replaced: couldn't save {path} first: {exc}") from exc
        return True

    def _restore_one(self, restic, snapshot_id, parent, name, into, expected,
                     overwrite, progress=None, stop_check=None):
        """Restore one item; returns (problems, how many kept their permissions). Restoring from the parent folder
        avoids rebuilding C\\Users\\..., which fails on Windows permissions."""
        def message(msg):
            if msg.get("message_type") == "status" and progress:
                progress(msg)
        problems, kept = [], 0
        try:
            problems += restic.run(
                "restore", f"{snapshot_id}:{to_restic(parent)}", "--target", into,
                "--include", "/" + escape_pattern(name), "--verify",
                "--overwrite", "always" if overwrite else "never",
                on_message=message, stop_check=stop_check).errors
        except ResticError as exc:
            real = [e for e in exc.errors if OWNERSHIP not in e[1]]
            kept = len(exc.errors) - len(real)
            problems += real or ([] if kept else [(ntpath.join(parent, name), str(exc))])
            # After any error restic skips checking the contents, so do it here.
            problems += self._compare(restic, snapshot_id, parent, name, into, expected, stop_check)
        # restic can report success having restored nothing, so look.
        for f in expected:
            dest = ntpath.join(into, ntpath.relpath(f.path, parent))
            try:
                size = os.stat(_long(dest)).st_size
            except OSError:
                problems.append((f.path, "Was not restored"))
                continue
            if size != f.size:
                problems.append((f.path, f"Restored as {size} bytes instead of {f.size}"))
        return problems, kept

    @staticmethod
    def _compare(restic, snapshot_id, parent, name, into, expected, stop_check=None):
        """Compare restored files with the backup, byte for byte."""
        path, problems, seen = ntpath.join(parent, name), [], set()

        def same(stream, original):
            seen.add(key(original))
            dest = ntpath.join(into, ntpath.relpath(original, parent))
            try:
                with open(_long(dest), "rb") as f:
                    while True:
                        if stop_check and stop_check():
                            raise Stopped(stop_check())
                        a, b = stream.read(1 << 20), f.read(1 << 20)
                        while a and len(a) < len(b):    # pipes return short reads
                            more = stream.read(len(b) - len(a))
                            if not more:
                                break
                            a += more
                        if a != b:
                            problems.append((original, "The restored copy differs from the backup"))
                            return
                        if not a:
                            return
            except OSError as exc:
                problems.append((original, f"Couldn't be checked: {exc}"))
        try:
            with restic.dump(snapshot_id, to_restic(path)) as stream:
                if len(expected) == 1 and key(expected[0].path) == key(path):
                    same(stream, path)
                else:
                    with tarfile.open(fileobj=stream, mode="r|") as tar:
                        for entry in tar:
                            if entry.isreg():
                                same(tar.extractfile(entry), from_restic(entry.name))
        except (ResticError, tarfile.TarError) as exc:
            problems.append((path, f"The contents couldn't be checked: {exc}"))
            return problems
        problems += [(f.path, "The contents couldn't be checked") for f in expected
                     if key(f.path) not in seen]
        return problems

    # ---- making room -------------------------------------------------------

    def removable(self, drive_id):
        """The snapshots that may be removed, oldest first. Always leaves the
        newest, and the newest one that had no problems."""
        snaps = [s for s in reversed(self.snapshots(drive_id)) if s["seq"] is not None]
        good = [i for i, s in enumerate(snaps) if s["complete"] != 0]
        return snaps[:min(len(snaps) - 1, good[-1] if good else len(snaps))] if snaps else []

    def only_copies(self, drive_id, snapshot_ids):
        """Files whose only backups, on any drive, are in these snapshots,
        which must be the drive's oldest."""
        last = max((self._snapshot(i)["seq"] for i in snapshot_ids), default=0)
        return [r["path"] for r in self.db.all(
            "SELECT DISTINCT path FROM versions v WHERE drive_id=?1 AND last<=?2 "
            "AND NOT EXISTS (SELECT 1 FROM versions o WHERE o.drive_id=?1 AND o.path=v.path "
            "AND o.last>?2) AND NOT EXISTS (SELECT 1 FROM versions o WHERE o.drive_id IN "
            "(SELECT id FROM drives WHERE id<>?1) AND o.path=v.path) ORDER BY path",
            drive_id, last)]

    def ways_to_make_room(self, drive_id, cancel=None):
        """[(snapshots to remove, bytes freed)], least first. Changes nothing.
        The first removes no snapshots, only leftovers of unfinished backups."""
        with self._exclusive():
            row = self.drive(drive_id)
            root = self._locate(row)
            restic, stop = self._repo(root, row["repo_id"]), self._stop_check(root, cancel)
            restic.unlock_stale()
            old = self.removable(drive_id)
            counts, n = {0, len(old)}, 1
            while n < len(old):
                counts.add(n)
                n *= 2
            found = []
            for n in sorted(counts):
                freed = self._prune(restic, [s["id"] for s in old[:n]], stop, "--dry-run")
                if freed > (found[-1][1] if found else 0):
                    found.append((old[:n], freed))
            return found

    def make_room(self, drive_id, snapshot_ids, cancel=None):
        """Remove these snapshots, the drive's oldest, and free their space."""
        with self._exclusive(), self._run("cleanup", drive_id) as out:
            row = self.drive(drive_id)
            if row["status"] == "retired":
                raise EngineError(f"{row['name']} is retired, so it is never written to.")
            allowed = [s["id"] for s in self.removable(drive_id)]
            if set(snapshot_ids) != set(allowed[:len(set(snapshot_ids))]):
                raise EngineError("Only a drive's oldest snapshots can be removed.")
            root = self._locate(row)
            restic, stop = self._repo(root, row["repo_id"]), self._stop_check(root, cancel)
            restic.unlock_stale()
            before = self.volumes.usage(root)[1]
            try:
                # Rewriting half-used files needs room for the new ones first.
                self._prune(restic, snapshot_ids, stop, f"--max-repack-size={before // 2 >> 20}M")
            finally:
                # Even if it was stopped, the snapshots may be gone already.
                with contextlib.suppress(ResticError, DriveError, OSError):
                    self._sync(drive_id, restic)
                    self._note_usage(drive_id, root)
            freed = max(0, self.volumes.usage(root)[1] - before)
            out.message = (f"{len(snapshot_ids)} snapshot{'' if len(snapshot_ids) == 1 else 's'} "
                           f"removed, {freed / GB:.1f} GB freed")
        return out

    @staticmethod
    def _prune(restic, snapshot_ids, stop_check, *options):
        said = {}
        restic.run(*(["forget", "--prune"] if snapshot_ids else ["prune"]), *options, *snapshot_ids,
                   on_message=lambda m: said.update(m) if isinstance(m, dict) and "bytes" in m else None,
                   stop_check=stop_check)
        size = said.get("bytes", {})
        return size.get("remove_total", 0) + size.get("unreferenced", 0)

    def room_made_since(self, run):
        """Whether space was freed on a drive after this run of it."""
        return bool(self.db.one("SELECT 1 FROM runs WHERE kind='cleanup' AND status='ok' "
                                "AND drive_id=? AND id>?", run["drive_id"], run["id"]))

    # ---- verification ------------------------------------------------------

    def verify(self, drive_id, percent=100, cancel=None, part=None):
        """Check the repository's structure, and read back this much of its
        data (100 reads everything), or one part of it: (3, 10) is the third
        tenth."""
        with self._exclusive(), self._run("verify", drive_id) as out:
            row = self.drive(drive_id)
            root = self._locate(row)
            restic = self._repo(root, row["repo_id"])
            restic.unlock_stale()
            args = ["check"]
            if part:
                args.append(f"--read-data-subset={part[0]}/{part[1]}")
            elif percent >= 100:
                args.append("--read-data")
            elif percent > 0:
                args.append(f"--read-data-subset={percent}%")
            result = restic.run(
                *args, ok=(0, 1), stop_check=self._stop_check(root, cancel))
            if result.code:
                self._locate(row)       # unplugged is not the same as damaged
                out.status = FAILED
                out.problems += result.errors
                out.message = f"The backups on {row['name']} are damaged"
            else:
                much = f"part {part[0]} of {part[1]}" if part else f"{min(percent, 100)}%"
                out.message = f"Read back {much} of the data; no damage found"
        return out

    def test_restore(self, drive_id, samples=5, max_bytes=GB // 2):
        """Restore a few random files to a temporary folder, and compare them
        with the originals where those haven't changed since."""
        with self._exclusive(), self._run("test_restore", drive_id) as out:
            row = self.drive(drive_id)
            snap = self.db.one("SELECT * FROM snapshots WHERE drive_id=? AND seq IS NOT NULL "
                               "ORDER BY epoch DESC LIMIT 1", drive_id)
            if not snap:
                raise EngineError(f"{row['name']} has no snapshots to test.")
            out.snapshot_id = snap["id"]
            restic = self._repo(self._locate(row), row["repo_id"])
            pool = [CatalogFile(*r) for r in self.db.all(
                "SELECT path,size,mtime FROM versions WHERE drive_id=? "
                "AND ? BETWEEN first AND last AND size<=?", drive_id, snap["seq"], max_bytes)]
            random.shuffle(pool)
            chosen, left = [], max_bytes
            for f in pool:
                if len(chosen) == samples:
                    break
                if f.size <= left:
                    chosen.append(f)
                    left -= f.size
            if not chosen:
                out.message = "There were no files small enough to test"
                return out
            compared = 0
            with tempfile.TemporaryDirectory(dir=self.data_dir) as tmp:
                for i, f in enumerate(chosen):
                    parent, name = ntpath.split(f.path)
                    into = norm(Path(tmp).absolute() / str(i))
                    problems, _ = self._restore_one(restic, snap["id"], parent, name, into, [f],
                                                    False)
                    out.problems += problems
                    if not problems:
                        same = self._same_as_original(ntpath.join(into, name), f.path)
                        compared += same is not None
                        if same is False:
                            out.problems.append((f.path, "The restored copy differs from the original"))
            out.message = (f"{len(chosen)} file(s) restored, "
                           f"{compared} compared with the originals")
            if out.problems:
                self._locate(row)
                out.status = FAILED
        return out

    def _stop_check(self, root, cancel):
        def check():
            if cancel is not None and cancel.is_set():
                return CANCELLED
            try:
                self.volumes.usage(root)
            except OSError:
                return UNPLUGGED
        return check

    @staticmethod
    def _same_as_original(restored, original):
        """True/False, or None if the original has changed or gone."""
        def digest(path):
            with open(_long(path), "rb") as f:
                return hashlib.file_digest(f, "sha256").digest()
        try:
            a, b = os.stat(_long(restored)), os.stat(_long(original))
            if (a.st_size, a.st_mtime_ns) != (b.st_size, b.st_mtime_ns):
                return None
            if b.st_file_attributes & ONLINE_ONLY:     # online-only: don't download it
                return None
            return digest(restored) == digest(original)
        except OSError:
            return None

    # ---- internals ---------------------------------------------------------

    def _snapshot(self, snapshot_id):
        row = self.db.one("SELECT * FROM snapshots WHERE id=?", snapshot_id)
        if not row or row["seq"] is None:
            raise EngineError("That snapshot isn't in the catalog.")
        return row

    def _locate(self, row):
        found, problems = self.connected()
        if row["id"] not in found:
            clash = [p for p in problems if "copies of the same" in p]
            raise DriveError(clash[0] if clash else f"Please plug in {row['name']}.")
        return found[row["id"]]

    def _repo(self, root, repo_id):
        """Open a drive's repository, making sure it's the one we expect."""
        restic = self.make_restic(drives.repo_path(root))
        if restic.repo_id() != repo_id:
            raise EngineError(f"The backups on {root} aren't the ones that belong to that drive.")
        return restic

    def _note_usage(self, drive_id, root):
        total, free = self.volumes.usage(root)
        self.db.do("UPDATE drives SET total=?, free=?, last_seen=? WHERE id=?",
                   total, free, _now(), drive_id)

    def _add_problem(self, out, item, message):
        out.problems.append((item, message))
        if out.status == OK:
            out.status = PARTIAL
        out.message = message
        with self.db.transaction() as con:
            con.execute("UPDATE runs SET status=?, message=? WHERE id=?",
                        (out.status, out.message, out.run_id))
            con.execute("INSERT INTO run_problems VALUES (?,?,?)", (out.run_id, item, message))

    @contextlib.contextmanager
    def _exclusive(self):
        if not self._busy.acquire(blocking=False):
            raise EngineError("SnapKeeper is already busy with another job.")
        try:
            yield
        finally:
            self._busy.release()

    @contextlib.contextmanager
    def _run(self, kind, drive_id):
        """Record a run. Expected failures end up in the Outcome; anything
        else is recorded as failed and raised."""
        cur = self.db.do("INSERT INTO runs (kind,drive_id,started,status) VALUES (?,?,?,'running')",
                         kind, drive_id, _now())
        out = Outcome(cur.lastrowid)
        try:
            yield out
        except Stopped as exc:
            out.status = exc.reason
            out.message = {FULL: "The drive is full", CANCELLED: "Cancelled",
                           UNPLUGGED: "The drive was unplugged"}[exc.reason]
        except DriveError as exc:
            out.status, out.message = UNPLUGGED, str(exc)
        except (EngineError, ResticError) as exc:
            out.status, out.message = FAILED, str(exc)
            if "not enough space on the disk" in str(exc).lower():
                out.status = FULL
        except BaseException as exc:
            out.status, out.message = FAILED, f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if out.saved:
                out.message += f". What was there before is saved in {out.saved}"
            with self.db.transaction() as con:
                con.execute("UPDATE runs SET finished=?, status=?, message=?, snapshot_id=? WHERE id=?",
                            (_now(), out.status, out.message, out.snapshot_id, out.run_id))
                con.executemany("INSERT INTO run_problems VALUES (?,?,?)",
                                [(out.run_id, str(i), str(m)) for i, m in out.problems])
