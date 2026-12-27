import shutil

import pytest

from snapkeeper.drives import DriveError
from snapkeeper.engine import Engine, EngineError


def test_new_letter_same_drive(bench):
    bench.include("docs")
    drive, root = bench.new_drive()
    bench.backup(drive)
    moved = root.with_name("now_F")
    root.rename(moved)
    bench.volumes.plugged[:] = [moved]
    bench.backup(drive)
    assert len(bench.engine.snapshots(drive)) == 2


def test_cloned_drive_is_refused(bench):
    bench.include("docs")
    drive, root = bench.new_drive()
    copy = root.with_name("copy")
    shutil.copytree(root, copy)
    bench.volumes.plugged.append(copy)
    out = bench.engine.backup(drive)
    assert out.status == "drive_missing" and "copies of the same" in out.message


def test_missing_repository_is_never_recreated(bench):
    bench.include("docs")
    drive, root = bench.new_drive()
    shutil.move(root / "SnapKeeper/repo", root / "elsewhere")
    assert bench.engine.backup(drive).status == "failed"
    assert not (root / "SnapKeeper/repo").exists()


def test_wont_set_up_twice(bench):
    _, root = bench.new_drive()
    with pytest.raises(EngineError):
        bench.engine.add_drive(root, "Other")


def test_rebuild_on_a_new_laptop(bench, tmp_path):
    bench.include("docs")
    drive, root = bench.new_drive()
    first = bench.backup(drive)
    bench.write("docs/a.txt", "changed")
    bench.backup(drive)
    bench.engine.retire_drive(drive)
    fresh = Engine(tmp_path / "data2", bench.volumes)
    try:
        assert fresh.adopt_drive(root) == drive
        assert fresh.drive(drive)["status"] == "retired"
        assert [v["size"] for v in fresh.versions(bench.src / "docs/a.txt")] == [7, 3]
        out = fresh.restore(first, [bench.src / "docs/a.txt"], tmp_path / "out")
        assert out.status == "ok", out.problems
        assert (tmp_path / "out/a.txt").read_text() == "one"
    finally:
        fresh.close()


def test_snapshots_removed_or_added_elsewhere(bench):
    e = bench.engine
    bench.include("docs")
    drive, root = bench.new_drive()
    first = bench.backup(drive)
    bench.write("docs/a.txt", "changed")
    second = bench.backup(drive)
    restic = e.make_restic(root / "SnapKeeper/repo")
    restic.run("forget", first)
    restic.run("backup", "--time", "2020-01-01 00:00:00", bench.src / "photos")
    e.sync_drive(drive)
    snaps = [s["id"] for s in e.snapshots(drive)]
    assert len(snaps) == 2 and snaps[0] == second and first not in snaps
    assert bench.names(snaps[1]) == ["photos/p.jpg"]
    assert [v["size"] for v in e.versions(bench.src / "docs/a.txt")] == [7]
    assert bench.names(second) == ["docs/a.txt", "docs/sub/b.txt"]


def test_interrupted_run_is_noted(bench):
    e = bench.engine
    e.db.do("INSERT INTO runs (kind,started,status) VALUES ('backup','x','running')")
    e.close()
    bench.engine = Engine(bench.tmp / "data", bench.volumes)
    assert bench.engine.db.one("SELECT status FROM runs")["status"] == "interrupted"


def test_real_volume_listing_is_safe():
    """Read-only look at this PC: must not fail on an empty card slot."""
    from snapkeeper.drives import Volumes, connected, on_physical_disk
    assert on_physical_disk("C:")
    v = Volumes()
    for root in v.roots():
        assert not str(root).upper().startswith("C:")
        assert v.usage(root)[0] > 0
    connected(v)


def test_backups_inside_a_folder_of_your_choice(bench):
    e = bench.engine
    bench.include("docs")
    root = bench.tmp / "big"
    (root / "@OLD").mkdir(parents=True)
    (root / "@OLD/keep.txt").write_text("mine")
    bench.volumes.plugged.append(root)
    for bad in ("a\\b", "..", "x:", "what?", "NUL", "dots."):
        with pytest.raises(DriveError):
            e.add_drive(root, "Big", bad)
    assert [p.name for p in root.iterdir()] == ["@OLD"]
    drive = e.add_drive(root, "Big", "@@SNAP_KEEPER")
    snap = bench.backup(drive)
    assert sorted(p.name for p in root.iterdir()) == ["@@SNAP_KEEPER", "@OLD"]
    home = root / "@@SNAP_KEEPER/SnapKeeper"
    assert (home / "repo/config").exists() and (home / "catalog.db").exists()
    with pytest.raises(EngineError):
        e.add_drive(root, "Again")
    # Renaming the folder later is fine.
    (root / "@@SNAP_KEEPER").rename(root / "Backups")
    bench.backup(drive)
    out = e.restore(snap, [bench.src / "docs/a.txt"], bench.tmp / "out")
    assert out.status == "ok", out.problems
    assert e.verify(drive).status == "ok"
    e.retire_drive(drive)
    e.forget_drive(drive)
    assert e.adopt_drive(root) == drive and e.drive(drive)["status"] == "retired"
    # A copy beside it is ambiguous, so neither is used.
    shutil.copytree(root / "Backups", root / "Copy")
    found, problems = e.connected()
    assert not found and "more than one" in problems[0]
