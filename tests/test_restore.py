import os

import pytest

from snapkeeper.engine import EngineError


def test_restore_folder_file_and_old_version(bench, tmp_path):
    e = bench.engine
    bench.write("docs/yes [a] $b.txt", "odd")
    bench.write("docs/yes a $b.txt", "decoy")
    bench.include("docs")
    drive, _ = bench.new_drive()
    first = bench.backup(drive)
    a = bench.write("docs/a.txt", "two")
    bench.backup(drive)

    out = e.restore(first, [bench.src / "docs"], tmp_path / "r1")
    assert out.status == "ok", out.problems
    assert (tmp_path / "r1/docs/a.txt").read_text() == "one"
    assert (tmp_path / "r1/docs/sub/b.txt").read_text() == "bee"
    out = e.restore(first, [str(bench.src / "docs/YES [a] $b.txt")], tmp_path / "r2")
    assert out.status == "ok", out.problems
    assert os.listdir(tmp_path / "r2") == ["yes [a] $b.txt"]

    # Back to where it came from: only when told to overwrite.
    out = e.restore(first, [a])
    assert out.status == "failed" and "already exists" in out.message
    assert a.read_text() == "two"
    assert e.restore(first, [a], overwrite=True).status == "ok"
    assert a.read_text() == "one"
    a.unlink()
    assert e.restore(first, [a]).status == "ok"
    assert a.read_text() == "one"


def test_restore_long_paths(bench, tmp_path):
    rel = "docs/" + "/".join(["d" * 60] * 5) + "/f.txt"
    path = "\\\\?\\" + str(bench.src / rel).replace("/", "\\")
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        f.write("deep")
    bench.include("docs")
    drive, _ = bench.new_drive()
    out = bench.engine.restore(bench.backup(drive), [bench.src / "docs"], tmp_path / "out")
    assert out.status == "ok", out.problems


def test_silent_non_restore_is_caught(bench, tmp_path):
    """If restic claims success but restores nothing, we must say so."""
    e = bench.engine
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    real = e.make_restic

    def lazy(repo):
        restic = real(repo)
        run = restic.run
        restic.run = lambda *a, **k: run("snapshots") if a[0] == "restore" else run(*a, **k)
        return restic
    e.make_restic = lazy
    out = e.restore(snap, [bench.src / "docs"], tmp_path / "out")
    assert out.status == "incomplete" and len(out.problems) == 2


def test_verify_and_test_restore(bench):
    e = bench.engine
    bench.include("docs", "photos")
    drive, root = bench.new_drive()
    bench.backup(drive)
    assert e.verify(drive).status == "ok"
    out = e.test_restore(drive)
    assert out.status == "ok" and out.message.startswith("3 file(s) restored, 3 compared")

    # Same size and date but different contents: must be noticed.
    p = bench.src / "photos/p.jpg"
    st = p.stat()
    p.write_bytes(b"y" * 5000)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert e.test_restore(drive).status == "failed"

    # Damage the drive: verification must notice.
    pack = max((f for f in (root / "SnapKeeper/repo/data").rglob("*") if f.is_file()),
               key=lambda f: f.stat().st_size)
    data = bytearray(pack.read_bytes())
    data[10] ^= 0xFF
    os.chmod(pack, 0o600)
    pack.write_bytes(data)
    out = e.verify(drive)
    assert out.status == "failed" and "damaged" in out.message
