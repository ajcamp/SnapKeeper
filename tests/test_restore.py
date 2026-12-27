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


def test_ownership_is_not_a_failure_but_damage_is(bench, tmp_path):
    """Files belonging to another account restore fine apart from the owner.
    restic then skips checking contents, so that has to happen here."""
    from pathlib import Path

    from snapkeeper.restic import ResticError
    e = bench.engine
    bench.write("docs/ünï [a] $b.bin", "z" * 3_000_000)
    bench.write("docs/empty.txt", "")
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    real, damage, extra = e.make_restic, [], []

    def denied(repo):
        restic = real(repo)
        run = restic.run

        def wrapped(*a, **k):
            result = run(*a, **k)
            if a[0] != "restore":
                return result
            for p in damage:
                p.write_bytes(b"y" + p.read_bytes()[1:])
            raise ResticError(1, "Fatal: There were 1 errors", [
                ("x", "error restoring security descriptor for: x : Access is denied.")] + extra)
        restic.run = wrapped
        return restic
    e.make_restic = denied
    out = e.restore(snap, [bench.src / "docs"], tmp_path / "r1")
    assert out.status == "ok" and out.kept == 1 and "another Windows account" in out.message
    out = e.restore(snap, [bench.src / "docs/ünï [a] $b.bin"], tmp_path / "r2")
    assert out.status == "ok", out.problems
    assert e.test_restore(drive).status == "ok"

    damage.append(Path(tmp_path / "r3/docs/ünï [a] $b.bin"))
    out = e.restore(snap, [bench.src / "docs"], tmp_path / "r3")
    assert out.status == "incomplete" and len(out.problems) == 1
    assert "differs" in out.problems[0][1]
    damage.clear()
    extra.append(("y", "disk trouble"))
    out = e.restore(snap, [bench.src / "docs"], tmp_path / "r4")
    assert out.status == "incomplete" and out.problems == [("y", "disk trouble")]


def test_replacing_another_accounts_file(bench):
    """The real thing: a file we may change but whose permissions we may not."""
    import subprocess
    e = bench.engine
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    a = bench.write("docs/a.txt", "newer")
    # "Modify" for everyone signed in, and no special rights for the owner.
    subprocess.run(["icacls", str(a), "/inheritance:r", "/grant", "*S-1-5-11:(M)",
                    "*S-1-3-4:(M)"], check=True, capture_output=True)
    out = e.restore(snap, [a], overwrite=True)
    assert out.status == "ok" and out.kept == 1, (out.message, out.problems)
    assert a.read_text() == "one"
