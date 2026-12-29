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
    assert e.restore(first, [a], save_to=tmp_path / "saved").status == "ok"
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
    out = e.restore(snap, [a], save_to=bench.tmp / "saved")
    assert out.status == "ok" and out.kept == 1, (out.message, out.problems)
    assert a.read_text() == "one"


def saved_in(folder, original):
    return folder / str(original).replace(":", "", 1)


def test_nothing_is_replaced_without_saving_it(bench, tmp_path):
    e, docs, save = bench.engine, bench.src / "docs", tmp_path / "saved"
    for name in ("same", "sneaky", "earlier", "late", "gone", "nowfolder"):
        bench.write(f"docs/{name}.txt", f"old {name}")
    (docs / "A").mkdir()                            # empty in the backup
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    bench.write("docs/earlier.txt", "second version")
    bench.backup(drive)
    before = (docs / "sneaky.txt").stat()
    bench.write("docs/a.txt", "newer")
    bench.write("docs/sneaky.txt", "NEW sneaky")    # same size and date
    os.utime(docs / "sneaky.txt", ns=(before.st_atime_ns, before.st_mtime_ns))
    bench.write("docs/A/full.txt", "full")
    bench.write("docs/extra.txt", "extra")
    (docs / "gone.txt").unlink()
    (docs / "sub/b.txt").unlink()                   # a file where a folder was
    (docs / "sub").rmdir()
    bench.write("docs/sub", "in the way")

    plan = e.plan_restore(snap, [docs])
    found = {os.path.relpath(r.path, docs): r for r in plan.replaced}
    assert set(found) == {"a.txt", "sneaky.txt", "earlier.txt", "sub"}
    assert found["a.txt"].newer and found["a.txt"].unsaved and found["sneaky.txt"].unsaved
    assert found["earlier.txt"].newer and not found["earlier.txt"].unsaved
    assert found["sub"].old_mtime is None and found["sub"].unsaved
    assert (docs / "a.txt").read_text() == "newer" and not save.exists()    # only looked

    bench.write("docs/late.txt", "edited while the question was up")
    bench.write("docs/gone.txt", "made while the question was up")
    out = e.restore(snap, [docs], save_to=save, plan=plan)
    assert out.status == "ok", (out.message, out.problems)
    assert out.saved == str(save) and str(save) in out.message
    for name, text in (("a.txt", "newer"), ("sneaky.txt", "NEW sneaky"), ("sub", "in the way"),
                       ("earlier.txt", "second version"), ("late.txt", "edited while the question was up"),
                       ("gone.txt", "made while the question was up")):
        assert saved_in(save, docs / name).read_text() == text
    assert not saved_in(save, docs / "same.txt").exists()
    assert (docs / "a.txt").read_text() == "one" and (docs / "sub/b.txt").read_text() == "bee"
    assert (docs / "sneaky.txt").read_text() == "old sneaky"
    assert (docs / "A/full.txt").read_text() == "full" and (docs / "extra.txt").read_text() == "extra"
    # Again: nothing differs, so nothing is saved.
    out = e.restore(snap, [docs], save_to=tmp_path / "again")
    assert out.status == "ok" and not out.saved and not (tmp_path / "again").exists()


def test_if_it_cant_be_saved_nothing_is_replaced(bench, tmp_path, monkeypatch):
    from snapkeeper import replace
    e = bench.engine
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    a, b = bench.write("docs/a.txt", "newer a"), bench.write("docs/sub/b.txt", "newer b")

    def unchanged():
        return a.read_text() == "newer a" and b.read_text() == "newer b"
    (tmp_path / "blocked").write_text("a file, so no folder can be made here")
    out = e.restore(snap, [bench.src / "docs"], save_to=tmp_path / "blocked/x")
    assert out.status == "failed" and "Nothing was replaced" in out.message and unchanged()
    real = replace.save

    def second_fails(path, folder):
        if path.endswith("b.txt"):
            raise OSError("disk trouble")
        real(path, folder)
    monkeypatch.setattr(replace, "save", second_fails)
    out = e.restore(snap, [bench.src / "docs"], save_to=tmp_path / "s")
    assert out.status == "failed" and "b.txt first: disk trouble" in out.message and unchanged()


def test_replacing_a_junction_keeps_what_it_points_to(bench, tmp_path):
    import subprocess
    e, sub, other = bench.engine, bench.src / "docs/sub", tmp_path / "elsewhere"
    bench.include("docs")
    drive, _ = bench.new_drive()
    snap = bench.backup(drive)
    (sub / "b.txt").unlink()
    sub.rmdir()
    other.mkdir()
    (other / "b.txt").write_text("precious")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(sub), str(other)], check=True, capture_output=True)
    out = e.restore(snap, [bench.src / "docs"], save_to=tmp_path / "saved")
    assert out.status == "ok", (out.message, out.problems)
    assert (sub / "b.txt").read_text() == "bee" and (other / "b.txt").read_text() == "precious"
    assert str(other) in saved_in(tmp_path / "saved", str(sub) + " (link).txt").read_text()
