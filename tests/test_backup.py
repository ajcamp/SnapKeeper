import threading


def test_snapshots_sizes_and_versions(bench):
    e = bench.engine
    bench.include("docs", "photos")
    drive, root = bench.new_drive()
    first = bench.backup(drive)
    bench.write("docs/a.txt", "one, changed")
    second = bench.backup(drive)

    assert bench.names(first) == ["docs/a.txt", "docs/sub/b.txt", "photos/p.jpg"]
    one = {r["path"]: r for r in e.folder_sizes(first)}
    docs, photos = one[str(bench.src / "docs")], one[str(bench.src / "photos")]
    assert (docs["files"], docs["bytes"], photos["bytes"]) == (2, 6, 5000)
    assert docs["added"] > 0 and photos["added"] > 0
    two = {r["path"]: r for r in e.folder_sizes(second)}
    assert two[str(bench.src / "docs")]["added"] > 0
    assert two[str(bench.src / "photos")]["added"] == 0     # nothing changed

    versions = e.versions(bench.src / "docs/a.txt")
    assert [v["size"] for v in versions] == [12, 3]
    assert [v["snapshot_id"] for v in versions] == [second, first]
    assert len(e.versions(bench.src / "photos/p.jpg")) == 1
    bench.volumes.plugged.clear()       # still searchable when unplugged
    assert [f.path for f in e.search("P.JP", e.snapshots()[0]["id"])] == [str(bench.src / "photos/p.jpg")]
    assert (root / "SnapKeeper/catalog.db").exists()


def test_nested_rules_and_odd_names(bench):
    e = bench.engine
    for f in ("x/no.txt", "x/mid/no.txt", "x/mid/y/yes.txt", "x/mid/y/deep/no.txt",
              "pay $HOME [1]/no.txt", "ünï [a] $b/yes.txt", "# !odd/yes.txt"):
        bench.write("tree/" + f, f)
    bench.include("tree", "tree/x/mid/y")
    for f in ("tree/x", "tree/x/mid/y/deep", "tree/pay $HOME [1]"):
        e.set_rule(bench.src / f, "exclude")
    drive, _ = bench.new_drive()
    assert sorted(bench.names(bench.backup(drive))) == sorted(
        ["tree/# !odd/yes.txt", "tree/x/mid/y/yes.txt", "tree/ünï [a] $b/yes.txt"])


def test_each_drive_takes_its_own_folders(bench):
    e = bench.engine
    bench.include("docs", "photos")
    small, _ = bench.new_drive("Small")
    e.set_drive_folders(small, [bench.src / "docs"])
    assert e.uncovered() == [str(bench.src / "photos")]
    assert bench.names(bench.backup(small)) == ["docs/a.txt", "docs/sub/b.txt"]
    # Adding a folder must not make restic treat the others as new.
    e.set_drive_folders(small, None)
    assert e.uncovered() == []
    sizes = {r["path"]: r["added"] for r in e.folder_sizes(bench.backup(small))}
    assert sizes[str(bench.src / "docs")] == 0 and sizes[str(bench.src / "photos")] > 0


def test_problems_are_reported(bench):
    e = bench.engine
    bench.include("docs", "gone")
    drive, _ = bench.new_drive()
    out = e.backup(drive)
    assert out.status == "incomplete" and out.snapshot_id
    assert out.problems[0][0] == str(bench.src / "gone")
    assert e.snapshots()[0]["complete"] == 0


def test_locked_file_is_reported(bench):
    import ctypes
    from ctypes import wintypes
    bench.include("docs")
    drive, _ = bench.new_drive()
    create = ctypes.windll.kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    handle = create(str(bench.src / "docs/a.txt"), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    try:
        out = bench.engine.backup(drive)
    finally:
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
    assert out.status == "incomplete"
    assert any("a.txt" in i + m for i, m in out.problems), out.problems
    from snapkeeper.health import only_locked
    assert only_locked(bench.engine, out.run_id), out.problems
    assert bench.names(out.snapshot_id) == ["docs/sub/b.txt"]


def test_full_unplugged_retired_cancelled(bench):
    e = bench.engine
    bench.include("docs")
    drive, root = bench.new_drive()
    bench.volumes.free = 1
    assert e.backup(drive).status == "drive_full"
    bench.volumes.free = bench.volumes.total // 2
    cancel = threading.Event()
    cancel.set()
    assert e.backup(drive, cancel=cancel).status == "cancelled"
    bench.volumes.plugged.clear()
    out = e.backup(drive)
    assert (out.status, out.message) == ("drive_missing", "Please plug in Blue.")
    bench.volumes.plugged.append(root)
    bench.backup(drive)
    e.retire_drive(drive)
    out = e.backup(drive)
    assert out.status == "failed" and "retired" in out.message


def test_fills_up_part_way(bench):
    """Killed mid-backup by the space guard, then works once there's room."""
    import os
    e = bench.engine
    for i in range(6):
        (bench.src / f"docs/big{i}.bin").write_bytes(os.urandom(60_000_000))
    bench.include("docs")
    drive, _ = bench.new_drive()
    calls = []
    normal = bench.volumes.usage

    def usage(root):
        calls.append(1)
        return (bench.volumes.total, 1) if len(calls) > 1 else normal(root)
    bench.volumes.usage = usage
    out = e.backup(drive)
    assert out.status == "drive_full" and len(calls) == 2 and not e.snapshots()
    bench.volumes.usage = normal
    bench.backup(drive)
    assert e.verify(drive).status == "ok"
