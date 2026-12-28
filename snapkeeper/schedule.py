"""Decides which drives are due for a backup. Nothing here waits or runs
anything, so it is easy to test: the window asks every so often."""
from datetime import timedelta

from .engine import CANCELLED, FULL, INTERRUPTED, OK, PARTIAL
from .health import now, only_locked, when

DEFAULT_TIME = "12:00"
RETRY = timedelta(hours=1)
RETRY_INTERRUPTED = timedelta(minutes=10)
CHECK_EVERY = timedelta(days=7)
PARTS = 10          # each check reads back a tenth, so all of it over ten checks


def last_slot(clock, at):
    """The most recent moment the daily time came round."""
    hour, minute = map(int, clock.split(":"))
    slot = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot if slot <= at else slot - timedelta(days=1)


def due(engine, connected, at=None):
    """Ids of connected drives to back up to now.

    Each drive gets one backup a day, at the set time or as soon after it as
    the PC is on and the drive is plugged in. A drive joins the schedule once
    it has had its first backup, so a drive that has only just been set up
    doesn't start filling before its folders have been chosen.
    """
    at = at or now()
    if engine.setting("schedule", "on") != "on":
        return []
    slot = last_slot(engine.setting("time", DEFAULT_TIME), at)
    found = []
    for d in engine.drives():
        if d["status"] != "active" or d["id"] not in connected:
            continue
        if not engine.db.one("SELECT 1 FROM snapshots WHERE drive_id=?", d["id"]):
            continue
        if engine.drive_folders(d["id"]) and _wanted(engine, d["id"], slot, at):
            found.append(d["id"])
    return found


def _wanted(engine, drive_id, slot, at):
    run = engine.db.one("SELECT * FROM runs WHERE kind='backup' AND drive_id=? AND status NOT IN "
                        "('running','drive_missing') ORDER BY id DESC LIMIT 1", drive_id)
    if not run or when(run["started"]) < slot:
        return True
    if run["status"] == FULL and engine.room_made_since(run):
        return True
    status, waited = run["status"], at - when(run["finished"] or run["started"])
    if status in (OK, CANCELLED, FULL):     # full: trying again won't help
        return False
    if status == INTERRUPTED:
        return waited >= RETRY_INTERRUPTED
    if status == PARTIAL and not only_locked(engine, run["id"]):
        return False
    return waited >= RETRY                  # failed, or files were in use


def checks_due(engine, connected, at=None):
    """Ids of connected drives whose weekly check is due."""
    at = at or now()
    if engine.setting("checks", "on") != "on":
        return []
    found = []
    for d in engine.drives():
        if d["status"] != "active" or d["id"] not in connected or not engine.db.one(
                "SELECT 1 FROM snapshots WHERE drive_id=? AND seq IS NOT NULL", d["id"]):
            continue
        run = engine.db.one("SELECT * FROM runs WHERE kind='verify' AND drive_id=? AND status NOT IN "
                            "('running','drive_missing') ORDER BY id DESC LIMIT 1", d["id"])
        wait = RETRY if run and run["status"] in (CANCELLED, INTERRUPTED) else CHECK_EVERY
        if not run or at - when(run["finished"] or run["started"]) >= wait:
            found.append(d["id"])
    return found


def next_part(engine, drive_id):
    done = engine.db.one("SELECT count(*) FROM runs WHERE kind='verify' AND status='ok' "
                         "AND drive_id=? AND message LIKE '%part%'", drive_id)[0]
    return done % PARTS + 1, PARTS
