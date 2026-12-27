from datetime import timedelta

import pytest

from snapkeeper import autostart, health, schedule
from snapkeeper.engine import Engine
from snapkeeper.health import BAD, WARN, now

LOCKED = "open x: The process cannot access the file because it is being used by another process."


def look(bench, days=0, clashes=()):
    e = bench.engine
    return [(i.level, i.key.split(":")[0], i.text) for i in health.check(
        e, e.connected()[0], clashes, now() + timedelta(days=days))]


def run(bench, drive, status, hours_ago=0, problems=(), kind="backup"):
    t = (now() - timedelta(hours=hours_ago)).isoformat()
    e = bench.engine
    rid = e.db.do("INSERT INTO runs (kind,drive_id,started,finished,status,message) "
                  "VALUES (?,?,?,?,?,'msg')", kind, drive, t, t, status).lastrowid
    for p in problems:
        e.db.do("INSERT INTO run_problems VALUES (?,'f',?)", rid, p)


def test_getting_stale(bench):
    assert [i[1] for i in look(bench)] == ["no-drive"]
    bench.include("docs")
    drive, _ = bench.new_drive()
    assert [i[:2] for i in look(bench)] == [(WARN, "never")]
    assert [i[:2] for i in look(bench, 8)] == [(BAD, "stale-bad")]  # never, for a week
    bench.backup(drive)
    assert look(bench) == look(bench, 1.9) == []
    assert [i[:2] for i in look(bench, 2.1)] == [(WARN, "stale")]
    bench.volumes.plugged.clear()
    level, _, text = look(bench, 7.1)[0]
    assert level == BAD and "7 days" in text and "plug in Blue" in text


def test_one_fresh_drive_is_enough(bench):
    bench.include("docs")
    a, _ = bench.new_drive("A")
    b, _ = bench.new_drive("B")
    bench.backup(a)
    bench.engine.db.do("UPDATE snapshots SET epoch=epoch-?", 30 * 86400)
    assert look(bench)[0][0] == BAD
    bench.backup(b)
    assert look(bench) == []


def test_undecided_and_uncovered(bench):
    e = bench.engine
    e.watch(bench.src)
    bench.include("docs", "photos")
    drive, _ = bench.new_drive()
    e.set_drive_folders(drive, [bench.src / "docs"])
    bench.backup(drive)
    bench.write("new/x", "x")
    assert {i[1] for i in look(bench)} == {"uncovered", "undecided", "never"}


@pytest.mark.parametrize("status,level", [
    ("failed", BAD), ("drive_full", BAD), ("incomplete", BAD), ("interrupted", WARN),
    ("cancelled", None), ("drive_missing", None), ("ok", None)])
def test_last_run_decides(bench, status, level):
    bench.include("docs")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    run(bench, drive, status, problems=["gone"] if status == "incomplete" else ())
    assert [i[0] for i in look(bench)] == ([level] if level is not None else [])


def test_locked_files_get_time_to_sort_themselves_out(bench):
    bench.include("docs")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    bench.engine.db.do("UPDATE runs SET started=?", (now() - timedelta(days=4)).isoformat())
    run(bench, drive, "incomplete", 5, [LOCKED])
    assert [i[0] for i in look(bench)] == [WARN]
    bench.engine.db.do("UPDATE runs SET started=? WHERE status='incomplete'",
                       (now() - timedelta(hours=60)).isoformat())
    run(bench, drive, "incomplete", 0, [LOCKED])
    assert [i[0] for i in look(bench)] == [BAD]
    run(bench, drive, "incomplete", 0, [LOCKED, "Access is denied."])
    assert [i[0] for i in look(bench)] == [BAD]


def test_damage_and_clones_are_red(bench):
    bench.include("docs")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    run(bench, drive, "failed", kind="verify")
    assert look(bench, clashes=["two copies"]) [0][0] == BAD
    assert len(look(bench, clashes=["two copies"])) == 2


def test_when_backups_are_due(bench):
    e = bench.engine
    bench.include("docs")
    drive, _ = bench.new_drive()
    noon = now().replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=1)
    due = lambda at: schedule.due(e, e.connected()[0], at)
    assert due(noon) == []              # hasn't had its first backup
    bench.backup(drive)

    def last(status, at, *problems):
        e.db.do("DELETE FROM runs")
        run(bench, drive, status, problems=problems)
        e.db.do("UPDATE runs SET started=?1, finished=?1", at.isoformat())
    h, m = timedelta(hours=1), timedelta(minutes=1)
    last("ok", noon - 20 * h)
    assert due(noon - m) == [] and due(noon) == [drive]
    last("ok", noon - m)                # by hand, just before: still runs at noon
    assert due(noon + m) == [drive]
    last("ok", noon + m)
    assert due(noon + 11 * h) == [] and due(noon + 24 * h) == [drive]
    last("ok", noon - 100 * h)          # PC was off for days
    assert due(noon - 3 * h) == [drive]
    last("failed", noon + m)
    assert due(noon + 30 * m) == [] and due(noon + 2 * h) == [drive]
    last("incomplete", noon + m, LOCKED)
    assert due(noon + 2 * h) == [drive]
    for status in ("drive_full", "cancelled"):
        last(status, noon + m)
        assert due(noon + 5 * h) == []
    last("incomplete", noon + m, "gone")
    assert due(noon + 5 * h) == []
    last("interrupted", noon + m)
    assert due(noon + 5 * m) == [] and due(noon + 12 * m) == [drive]
    last("ok", noon - 12 * h)
    e.set_setting("time", "18:30")
    assert due(noon) == [] and due(noon + 7 * h) == [drive]
    e.set_setting("schedule", "off")
    assert due(noon + 7 * h) == []
    e.set_setting("schedule", "on")
    bench.volumes.plugged.clear()
    assert due(noon + 7 * h) == []


def test_catalog_upgrade(bench):
    e = bench.engine
    bench.include("docs")
    e.db.con.executescript("DROP TABLE settings; ALTER TABLE rules DROP COLUMN since; "
                           "PRAGMA user_version=1;")
    e.close()
    e = bench.engine = Engine(bench.tmp / "data", bench.volumes)
    assert e.rules().top_roots() == [str(bench.src / "docs")]
    since = e.db.one("SELECT since FROM rules")[0]
    assert abs(now() - health.when(since)) < timedelta(minutes=1)
    e.set_setting("a", "b")
    assert e.setting("a") == "b" and (bench.tmp / "data/catalog-v1.db").exists()


def test_deciding_again_keeps_the_date(bench):
    e = bench.engine
    bench.include("docs")
    e.db.do("UPDATE rules SET since='2020-01-01T00:00:00+00:00'")
    bench.include("docs")
    assert e.db.one("SELECT since FROM rules")[0].startswith("2020")


def test_autostart_entry():
    name = "SnapKeeper-selftest"
    try:
        assert not autostart.enabled(name)
        autostart.enable(True, name)
        assert autostart.enabled(name)
    finally:
        autostart.enable(False, name)
    assert not autostart.enabled(name)
