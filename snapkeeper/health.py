"""Are the backups healthy? One list of issues drives the tray icon, the
alerts and the window, so they can't disagree."""
import re
from collections import namedtuple
from datetime import datetime, timedelta

from .engine import CANCELLED, FAILED, FULL, INTERRUPTED, OK, PARTIAL, UNPLUGGED
from .paths import key

GOOD, WARN, BAD = 0, 1, 2
STALE, VERY_STALE = timedelta(days=2), timedelta(days=7)
LOCKED_TOO_LONG = timedelta(days=2)
UNCHECKED = timedelta(days=30)

# key stays the same while the issue does, so each one is only announced once.
Issue = namedtuple("Issue", "level key text tab")

LOCKED = re.compile(r"being used by another process|locked a portion of the file", re.I)


def now():
    return datetime.now().astimezone()


def when(text):
    return datetime.fromisoformat(text).astimezone()


def only_locked(engine, run_id):
    """True if a run's only problems were files another program had open.
    Those usually sort themselves out."""
    rows = engine.run_problems(run_id)
    return bool(rows) and all(LOCKED.search(r["message"]) for r in rows)


def latest_run(engine, drive_id, kind="backup"):
    """The newest run that says anything about the state of the backups."""
    return engine.db.one(
        "SELECT * FROM runs WHERE drive_id=? AND kind=? AND status NOT IN ('running',?,?,?) "
        "ORDER BY id DESC LIMIT 1", drive_id, kind, CANCELLED, UNPLUGGED,
        # Only for backups does this matter; a check just hasn't happened.
        INTERRUPTED if kind != "backup" else "running")


def _names(paths, most=3):
    text = ", ".join(paths[:most])
    return text + (f" and {len(paths) - most} more" if len(paths) > most else "")


def _days(delta):
    return "1 day" if delta.days == 1 else f"{delta.days} days"


def check(engine, connected, clashes=(), at=None):
    """Issues, worst first. An empty list means healthy."""
    at = at or now()
    issues = [Issue(BAD, "clash:" + c, c, "drives") for c in clashes]
    drives = engine.drives()
    active = [d for d in drives if d["status"] == "active"]
    for d in drives:
        for kind, what in (("verify", "Verification"), ("test_restore", "A test restore")):
            run = latest_run(engine, d["id"], kind)
            if run and run["status"] in (FAILED, PARTIAL):
                issues.append(Issue(BAD, f"{kind}:{d['id']}",
                                    f"{what} failed on {d['name']}: {run['message']}", "history"))
    for d in active:
        run = latest_run(engine, d["id"])
        if run:
            issues += _run_issue(engine, d, run, at)
        issues += _room(engine, d, run) + _unchecked(engine, d, at)

    roots = engine.rules().top_roots()
    if not active:
        issues.append(Issue(WARN, "no-drive", "No backup drive has been set up", "drives"))
    elif not roots:
        issues.append(Issue(WARN, "no-folders", "No folders are included yet", "folders"))
    else:
        uncovered = engine.uncovered()
        if uncovered:
            issues.append(Issue(WARN, "uncovered:" + "|".join(uncovered),
                                "Not set to go on any drive: " + _names(uncovered), "drives"))
        issues += _stale(engine, roots, active, connected, at)
    undecided = engine.undecided()
    if undecided:
        n = len(undecided)
        issues.append(Issue(WARN, "undecided:" + "|".join(undecided),
                            f"{n} folder{'s need' if n > 1 else ' needs'} a decision: "
                            + _names(undecided), "folders"))
    return sorted(issues, key=lambda i: -i.level)


def _run_issue(engine, d, run, at):
    status, name, tag = run["status"], d["name"], f"{d['id']}:{run['status']}"
    if status == OK:
        return []
    if status == INTERRUPTED:
        return [Issue(WARN, tag, f"The last backup to {name} was interrupted. "
                      "It will be tried again", "history")]
    if status == FULL and engine.room_made_since(run):
        return [Issue(WARN, tag + ":cleared", f"{name} was full. Room has been made, so the next "
                      "backup to it will try again", "drives")]
    if status == FULL:
        return [Issue(BAD, tag, f"{name} is full, so it can't take new backups", "drives")]
    if status == PARTIAL and only_locked(engine, run["id"]):
        # Since when has every backup had this trouble?
        since = engine.db.one(
            "SELECT min(started) FROM runs WHERE kind='backup' AND drive_id=?1 AND status=?2 "
            "AND id > coalesce((SELECT max(id) FROM runs WHERE kind='backup' AND drive_id=?1 "
            "AND status=?3), 0)", d["id"], PARTIAL, OK)[0]
        n = len(engine.run_problems(run["id"]))
        files = f"{n} open file{'s' if n > 1 else ''}"
        if at - when(since) < LOCKED_TOO_LONG:
            return [Issue(WARN, tag + ":locked", f"{files} couldn't be backed up to {name} "
                          "yet. It will be tried again", "history")]
        return [Issue(BAD, tag + ":locked-long", f"{files} couldn't be backed up to {name} "
                      "for days. Close the programs using them, then back up", "history")]
    if status == PARTIAL:
        rows = engine.run_problems(run["id"])
        detail = f"{rows[0]['item']}: {rows[0]['message']}" if rows else run["message"]
        more = f" (and {len(rows) - 1} more)" if len(rows) > 1 else ""
        return [Issue(BAD, tag, f"The last backup to {name} had problems. {detail}{more}",
                      "history")]
    return [Issue(BAD, tag, f"The last backup to {name} failed: {run['message']}", "history")]


def _room(engine, d, run):
    """A warning before a drive fills up, so there is time to choose."""
    if (run and run["status"] == FULL) or not d["total"]:
        return []
    reserve = engine.reserve(d["total"])
    if d["free"] >= 2 * reserve:
        return []
    left = max(0, d["free"] - reserve) / (1 << 30)
    return [Issue(WARN, f"room:{d['id']}", f"{d['name']} is almost full: room for {left:.1f} GB "
                  "more. Make room on it, or get another drive ready", "drives")]


def _unchecked(engine, d, at):
    if engine.setting("checks", "on") != "on":
        return []
    last = engine.db.one("SELECT max(finished) FROM runs WHERE kind='verify' AND status='ok' "
                         "AND drive_id=?", d["id"])[0]
    if not last:
        last = engine.db.one("SELECT min(time) FROM snapshots WHERE drive_id=?", d["id"])[0]
    if not last or at - when(last) < UNCHECKED:
        return []
    return [Issue(WARN, f"unchecked:{d['id']}", f"The backups on {d['name']} haven't been checked "
                  f"for {_days(at - when(last))}. Leave it plugged in for a while", "drives")]


def _stale(engine, roots, active, connected, at):
    """Judge each folder by its newest copy on any drive: a drive that stays
    in a drawer is fine as long as another one is up to date."""
    newest = {r["path"].lower(): r["epoch"] for r in engine.db.all(
        "SELECT f.path, max(s.epoch) AS epoch FROM snapshot_folders f "
        "JOIN snapshots s ON s.id=f.snapshot_id GROUP BY f.path")}
    since = {r["path"].lower(): r["since"] for r in engine.db.all("SELECT path, since FROM rules")}
    never, warn, bad, worst, wanted = [], [], [], timedelta(0), set()
    for root in roots:
        stamp = newest.get(key(root))
        start = (datetime.fromtimestamp(stamp).astimezone() if stamp
                 else when(since[key(root)]))
        age = at - start
        if age >= VERY_STALE:
            bad.append(root)
        elif age >= STALE:
            warn.append(root)
        elif not stamp:
            never.append(root)
            continue
        else:
            continue
        worst = max(worst, age)
        wanted |= {d["name"] for d in active if d["id"] not in connected
                   and key(root) in {key(f) for f in engine.drive_folders(d["id"])}}
    plug = f". Please plug in {' or '.join(sorted(wanted))}" if wanted else ""
    out = []
    if bad:
        out.append(Issue(BAD, "stale-bad", f"No backup for {_days(worst)}: {_names(bad)}{plug}",
                         "drives"))
    if warn:
        text = f"No backup for {'over 2 days' if bad else _days(worst)}: {_names(warn)}{plug}"
        out.append(Issue(WARN, "stale", text, "drives"))
    if never:
        out.append(Issue(WARN, "never:" + "|".join(never), "Not backed up yet: " + _names(never),
                         "drives"))
    return out
