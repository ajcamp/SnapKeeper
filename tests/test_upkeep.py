"""Full drives, automatic checks, and the list of files not backed up."""
import os
import threading
from datetime import timedelta


from snapkeeper import health, review, schedule

from snapkeeper.paths import key
from test_window import pick, run, wait, window     # noqa: F401


def real_free(bench, root):
    """Make the pretend drive's free space follow what is really stored."""
    start = 50 << 30

    def usage(where):
        used = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        return bench.volumes.total, start - used
    bench.volumes.usage = usage


def three_snapshots(bench):
    """a big file that comes and goes, one that changes, one that stays"""
    drive, root = bench.new_drive()
    bench.include("docs")
    (bench.src / "docs/gone.bin").write_bytes(os.urandom(9_000_000))
    ids = [bench.backup(drive)]
    (bench.src / "docs/gone.bin").unlink()
    (bench.src / "docs/v.bin").write_bytes(os.urandom(5_000_000))
    ids.append(bench.backup(drive))
    (bench.src / "docs/v.bin").write_bytes(os.urandom(5_000_000))
    ids.append(bench.backup(drive))
    return drive, root, ids


def test_make_room(bench):
    e = bench.engine
    drive, root, ids = three_snapshots(bench)
    real_free(bench, root)
    before = e.volumes.usage(root)[1]
    ways = e.ways_to_make_room(drive)
    assert [[s["id"] for s in snaps] for snaps, _ in ways] == [ids[:1], ids[:2]]
    assert 9_000_000 < ways[0][1] < 10_000_000 and 14_000_000 < ways[1][1] < 15_500_000
    assert e.volumes.usage(root)[1] == before and len(e.snapshots(drive)) == 3   # only looked
    gone = str(bench.src / "docs/gone.bin")
    assert [key(p) for p in e.only_copies(drive, ids[:1])] == [key(gone)]
    for wrong in (ids[1:2], ids, ids[2:]):
        with_error = e.make_room(drive, wrong)
        assert with_error.status == "failed" and "oldest" in with_error.message
    assert len(e.snapshots(drive)) == 3

    out = e.make_room(drive, ids[:1])
    assert out.status == "ok" and out.message.startswith("1 snapshot removed"), out.message
    assert e.volumes.usage(root)[1] - before > 9_000_000
    assert [s["id"] for s in e.snapshots(drive)] == [ids[2], ids[1]]
    assert not e.versions(gone) and len(e.versions(bench.src / "docs/v.bin")) == 2
    # What is left is whole, and backups go on.
    assert e.verify(drive).status == "ok"
    assert e.restore(ids[1], [bench.src / "docs"], bench.tmp / "old").status == "ok"
    bench.backup(drive)
    e.retire_drive(drive)
    assert e.make_room(drive, [ids[1]]).status == "failed"


def test_a_copy_on_another_drive_counts(bench):
    e = bench.engine
    drive, _ = bench.new_drive()
    other, _ = bench.new_drive("Other")
    bench.include("docs")
    old = bench.write("docs/old.txt", "x")
    first = bench.backup(drive)
    bench.backup(other)
    old.unlink()
    bench.backup(drive)
    assert e.only_copies(drive, [first]) == []
    e.forget_drive(other)
    assert len(e.only_copies(drive, [first])) == 1


def test_never_offers_the_last_good_snapshot(bench):
    e = bench.engine
    drive, _, ids = three_snapshots(bench)
    e.db.do("UPDATE snapshots SET complete=0 WHERE id IN (?,?)", ids[1], ids[2])
    assert e.removable(drive) == []
    e.db.do("UPDATE snapshots SET complete=1 WHERE id=?", ids[1])
    assert [s["id"] for s in e.removable(drive)] == ids[:1]


def test_leftovers_of_an_unfinished_backup(bench):
    e = bench.engine
    drive, root = bench.new_drive()
    bench.include("docs")
    (bench.src / "docs/big.bin").write_bytes(os.urandom(9_000_000))
    snap = bench.backup(drive)
    e.make_restic(root / "SnapKeeper/repo").run("forget", snap)     # data left behind
    e.sync_drive(drive)
    (snaps, freed), = e.ways_to_make_room(drive)
    assert snaps == [] and freed > 9_000_000
    assert e.make_room(drive, []).status == "ok" and e.ways_to_make_room(drive) == []


def test_stopping_part_way_leaves_a_sound_drive(bench):
    e = bench.engine
    drive, _, ids = three_snapshots(bench)
    cancel = threading.Event()
    cancel.set()
    assert e.make_room(drive, ids[:2], cancel).status in ("cancelled", "ok")
    assert e.verify(drive).status == "ok" and e.snapshots(drive)[0]["id"] == ids[2]


def test_full_then_cleared_is_tried_again(bench):
    e = bench.engine
    drive, _, ids = three_snapshots(bench)
    bench.volumes.free = 1
    assert e.backup(drive).status == "drive_full"
    connected, _ = e.connected()
    later = health.now() + timedelta(minutes=1)
    e.set_setting("time", later.strftime("%H:%M"))      # today's slot hasn't come
    assert schedule.due(e, connected) == []
    level = lambda: [i for i in health.check(e, connected) if "full" in i.text][0].level
    assert level() == health.BAD
    bench.volumes.free = bench.volumes.total // 2
    assert e.make_room(drive, ids[:1]).status == "ok"
    assert level() == health.WARN and schedule.due(e, connected) == [drive]
    bench.backup(drive)
    assert not schedule.due(e, connected) and not any(
        "full" in i.text for i in health.check(e, connected))
    bench.volumes.free = e.reserve(bench.volumes.total) * 3 // 2
    e.sync_drive(drive)
    assert any("almost full" in i.text for i in health.check(e, connected))


def test_weekly_checks(bench):
    e = bench.engine
    drive, _ = bench.new_drive()
    bench.include("docs")
    connected, _ = e.connected()
    assert schedule.checks_due(e, connected) == []
    bench.backup(drive)
    assert schedule.checks_due(e, connected) == [drive] and schedule.checks_due(e, {}) == []
    parts = []
    for _ in range(2):
        parts.append(schedule.next_part(e, drive))
        assert e.verify(drive, part=parts[-1]).status == "ok"
    assert parts == [(1, 10), (2, 10)]
    at = health.now()
    assert schedule.checks_due(e, connected, at + timedelta(days=6)) == []
    assert schedule.checks_due(e, connected, at + timedelta(days=8)) == [drive]
    late = lambda days: [i.text for i in health.check(e, connected, at=at + timedelta(days=days))
                         if "haven't been checked" in i.text]
    assert late(31) and not late(29)
    e.set_setting("checks", "off")
    assert not late(31) and not schedule.checks_due(e, connected, at + timedelta(days=8))
    # An interrupted check doesn't hide damage that was found.
    for status in ("failed", "interrupted"):
        e.db.do("INSERT INTO runs (kind,drive_id,started,finished,status) VALUES "
                "('verify',?,?,?,?)", drive, at.isoformat(), at.isoformat(), status)
    assert any("Verification failed" in i.text for i in health.check(e, connected))


def test_unplugged_during_a_check_is_not_damage(bench):
    e = bench.engine
    drive, _ = bench.new_drive()
    bench.include("docs")
    bench.backup(drive)
    make = e.make_restic

    def pulled(repo):
        restic = make(repo)
        normal = restic.run

        def run_it(*args, **kw):
            if args[0] == "check":
                bench.volumes.plugged.clear()
                args = ("check", "--no-such-option")
                kw["ok"] = (0, 1)
            return normal(*args, **kw)
        restic.run = run_it
        return restic
    e.make_restic = pulled
    out = e.verify(drive)
    assert out.status == "drive_missing", out


def test_list_of_files_not_backed_up(bench):
    e, home = bench.engine, bench.tmp / "home"
    def put(rel, size=10):
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"secret words" * size)
        return p
    e.watch(home)
    put("loose.docx"), put("Saved/safe.txt"), put("Saved/not/this.txt"), put("Desktop/tax ü.pdf")
    put("AppData/Local/junk.bin"), put("AppData/Roaming/Mail/Profiles/inbox")
    put("OneDrive/cloud.txt"), put("Desktop/node_modules/x.js")
    for i in range(20):
        put(f"Many/{i}.txt")
    e.set_rule(home / "Saved", "include")
    e.set_rule(home / "Saved/not", "exclude")
    e.set_rule(home / "Desktop", "exclude")
    path, files, folders = review.write(e, home=home)
    text = path.read_text("utf-8")
    assert (files, folders) == (23, 4)
    for there in ("loose.docx", "tax ü.pdf", "this.txt", "and 5 more", "Mail  (1 files"):
        assert there in text, there
    for absent in ("safe.txt", "junk.bin", "cloud.txt", "x.js", "inbox", "secret"):
        assert absent not in text, absent
    # Next time, only what's new.
    since = float(e.setting("reviewed")) + 5
    fresh = put("Desktop/new.txt")
    os.utime(fresh, (since + 9, since + 9))
    path, files, _ = review.write(e, since, home)
    assert files == 1 and "new.txt" in path.read_text("utf-8")
    assert review.write(e, home=home, stopped=lambda: True) is None


def test_window_full_drive(bench, window):      # noqa: F811
    from snapkeeper.ui.room import RETIRE, MakeRoom
    w, tab, e = window, window.drives, bench.engine
    drive, _, ids = three_snapshots(bench)
    w.refresh()
    asked = []

    def ask(name, ways):
        asked.append(ways)
        dialog = MakeRoom(name, ways, w)
        assert not dialog.ok.isEnabled()        # nothing chosen beforehand
        dialog.group.button(answer).click()
        assert dialog.ok.isEnabled()
        return dialog.choice()
    tab.ask_room = ask
    bench.volumes.free = 1
    answer = 0
    w.go.click()                                # full, so it asks by itself
    wait(w, lambda: asked and not w.jobs.busy)
    assert w.tabs.currentWidget() is tab and tab.current() == drive
    assert len(e.snapshots(drive)) == 2 and "removed" in w.status.text()
    assert len(asked[0][0][2]) == 1             # gone.bin has no other copy
    tab.ask_room = lambda *_: None              # decide later
    run(w, tab.room)
    assert len(e.snapshots(drive)) == 2 and e.drive(drive)["status"] == "active"
    tab.ask_room = lambda *_: RETIRE
    run(w, tab.room)
    assert e.drive(drive)["status"] == "retired" and not tab.room.isEnabled()
    assert tab.check.isEnabled()


def test_window_checks_by_itself(bench, window):        # noqa: F811
    from snapkeeper.ui import window as module
    w, e = window, bench.engine
    pick(w.folders, bench.src / "docs", bench.src / "photos")
    w.folders.include.click()
    drive, root = bench.new_drive()
    w.refresh()
    run(w, w.go)
    w.started -= module.SETTLE + 1
    w.isActiveWindow = lambda: False
    w.tick()
    assert w.jobs.busy
    wait(w, lambda: not w.jobs.busy)
    assert [r["kind"] for r in e.runs()][:2] == ["test_restore", "verify"]
    assert "are fine" in w.status.text() and not w.issues
    w.tick()
    assert not w.jobs.busy
    # Damage turns up as red.
    pack = next(f for f in (root / "SnapKeeper/repo/data").rglob("*") if f.is_file())
    pack.chmod(0o666)
    pack.write_bytes(b"\\0" * pack.stat().st_size)
    assert w.drives.run_check(drive, full=True)
    wait(w, lambda: not w.jobs.busy)
    assert w.issues[0].level == health.BAD and "damaged" in w.status.text()


def test_window_review(bench, window):          # noqa: F811
    w, made = window, []
    w.folders.offer_review = lambda *a: made.append(a)
    run(w, w.folders.review)
    (path, files, _), = made
    assert files == 3 and "p.jpg" in path.read_text("utf-8")
