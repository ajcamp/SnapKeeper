"""Saved setups: the folder decisions, what goes on each drive, and the daily
schedule, kept under a name so they can be brought back later."""
import json
from dataclasses import dataclass, field

from .engine import EngineError, _now
from .paths import key
from .rules import EXCLUDE, INCLUDE, UNDECIDED
from .schedule import DEFAULT_TIME

PREFIX = "setup:"
PREVIOUS = "Before the last change of setup"    # saved by itself, to allow undoing


@dataclass
class Changes:
    """What using a setup would change."""
    rules: dict = field(default_factory=dict)       # {path: new state}
    drives: list = field(default_factory=list)      # [(drive row, folders or None)]
    schedule: tuple = None                          # (on/off, time)
    missing: list = field(default_factory=list)     # its drives that aren't on the list now
    others: list = field(default_factory=list)      # drives it says nothing about

    def __bool__(self):
        return bool(self.rules or self.drives or self.schedule)


def current(engine):
    db = engine.db
    return {
        "saved": _now(),
        "rules": {r["path"]: r["state"] for r in db.all("SELECT path,state FROM rules")},
        "drives": [{"id": d["id"], "name": d["name"], "folders": _ticked(engine, d)}
                   for d in _active(engine)],
        "schedule": [engine.setting("schedule", "on"), engine.setting("time", DEFAULT_TIME)]}


def _active(engine):
    return [d for d in engine.drives() if d["status"] == "active"]


def _ticked(engine, drive):
    """None means everything that is included."""
    return None if drive["all_folders"] else engine.drive_folders(drive["id"])


def names(engine):
    found = [r["name"][len(PREFIX):] for r in engine.db.all(
        "SELECT name FROM settings WHERE substr(name,1,?)=?", len(PREFIX), PREFIX)]
    return sorted(found, key=lambda n: (n == PREVIOUS, n.lower()))


def load(engine, name):
    value = engine.setting(PREFIX + name)
    if value is None:
        raise EngineError(f"There is no setup called {name}.")
    return json.loads(value)


def existing(engine, name):
    """The saved name that differs from this one only in capitals, if any."""
    return next((n for n in names(engine) if n.lower() == name.strip().lower()), None)


def save(engine, name):
    """Save the current choices, replacing any setup with the same name."""
    name = name.strip()
    if not name:
        raise EngineError("Give the setup a name.")
    if name.lower() == PREVIOUS.lower():
        raise EngineError("SnapKeeper uses that name itself. Choose another.")
    name = existing(engine, name) or name
    engine.set_setting(PREFIX + name, json.dumps(current(engine)))
    return name


def delete(engine, name):
    engine.db.do("DELETE FROM settings WHERE name=?", PREFIX + name)


def changes(engine, name):
    setup, out = load(engine, name), Changes()
    now = {key(r["path"]): (r["path"], r["state"]) for r in engine.db.all("SELECT * FROM rules")}
    for path, state in setup["rules"].items():
        if now.get(key(path), (path, UNDECIDED))[1] != state:
            out.rules[path] = state
    kept = {key(p) for p in setup["rules"]}
    out.rules.update({path: UNDECIDED for k, (path, _) in now.items() if k not in kept})

    left = _active(engine)
    for want in setup["drives"]:
        # By name too, for a drive that was erased and set up again.
        drive = (next((d for d in left if d["id"] == want["id"]), None)
                 or next((d for d in left if d["name"].lower() == want["name"].lower()), None))
        if not drive:
            out.missing.append(want["name"])
            continue
        left.remove(drive)
        have, folders = _stored(engine, drive), want["folders"]
        if have != (None if folders is None else {key(f) for f in folders}):
            out.drives.append((drive, folders))
    out.others = [d["name"] for d in left]
    have = [engine.setting("schedule", "on"), engine.setting("time", DEFAULT_TIME)]
    if have != setup["schedule"]:
        out.schedule = tuple(setup["schedule"])
    return out


def _stored(engine, drive):
    folders = _ticked(engine, drive)
    return None if folders is None else {key(f) for f in folders}


def use(engine, name):
    """Bring a setup back. What was there before is kept as PREVIOUS."""
    todo = changes(engine, name)
    before, stamp = json.dumps(current(engine)), _now()
    with engine.db.transaction() as con:        # all of it or nothing
        con.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (PREFIX + PREVIOUS, before))
        for path, state in todo.rules.items():
            con.execute("DELETE FROM rules WHERE path=?", (path,))
            if state in (INCLUDE, EXCLUDE):
                con.execute("INSERT INTO rules VALUES (?,?,?)", (path, state, stamp))
        for drive, folders in todo.drives:
            con.execute("UPDATE drives SET all_folders=? WHERE id=?", (folders is None, drive["id"]))
            con.execute("DELETE FROM drive_folders WHERE drive_id=?", (drive["id"],))
            con.executemany("INSERT OR IGNORE INTO drive_folders VALUES (?,?)",
                            [(drive["id"], f) for f in folders or ()])
        if todo.schedule:
            con.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                            zip(("schedule", "time"), todo.schedule))
    return todo
