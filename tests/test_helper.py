"""The real helper script, run without admin rights: everything but the
shadow copy itself."""
import json
import shutil
import subprocess
import threading

import pytest

from snapkeeper.helper import APP, Helper, Unavailable


@pytest.fixture
def helper(bench):
    home = bench.tmp / "helper home"
    (home / "out").mkdir(parents=True)
    script = (APP / "helper/backup-helper.ps1").read_text("utf-8")
    assert script.count("'--use-fs-snapshot', ") == 1
    (home / "backup-helper.ps1").write_text(script.replace("'--use-fs-snapshot', ", ""), "utf-8")
    shutil.copy(APP / "bin/restic.exe", home)
    started = []

    def start():
        started.append(subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(home / "backup-helper.ps1"), "-RequestDir", str(bench.tmp / "requests")],
            creationflags=subprocess.CREATE_NO_WINDOW))
    h = Helper(home, bench.tmp / "requests", start)
    h.installed = lambda: True
    h.started = started
    bench.engine.helper = h
    yield h
    for p in started:
        p.wait(20)


def test_backup_through_helper(bench, helper):
    e = bench.engine
    bench.write("docs/ünï [a] $b.txt", "odd")
    bench.write("docs/skip/no.txt", "no")
    bench.include("docs")
    e.set_rule(bench.src / "docs/skip", "exclude")
    root = bench.tmp / "usb"
    root.mkdir()
    bench.volumes.plugged.append(root)
    drive = e.add_drive(root, "Blue", "@@SNAP_KEEPER")
    snap = bench.backup(drive)
    assert len(helper.started) == 1
    assert sorted(bench.names(snap)) == ["docs/a.txt", "docs/sub/b.txt", "docs/ünï [a] $b.txt"]
    assert e.folder_stats(bench.src / "docs")["added"] > 0
    out = e.restore(snap, [bench.src / "docs"], bench.tmp / "back")
    assert out.status == "ok", out.problems
    bench.include("gone")
    assert e.backup(drive).status == "incomplete"


def test_cancel_and_fallback(bench, helper):
    import os
    e = bench.engine
    for i in range(8):
        (bench.src / f"docs/big{i}.bin").write_bytes(os.urandom(60_000_000))
    bench.include("docs")
    drive, _ = bench.new_drive()
    cancel, normal = threading.Event(), helper._start

    def start():
        normal()
        cancel.set()
    helper._start = start
    assert e.backup(drive, cancel=cancel).status == "cancelled"
    helper.started[0].wait(20)
    assert not e.snapshots()

    def broken():
        raise Unavailable("no such task")
    helper._start = broken
    out = e.backup(drive)
    assert out.status == "ok" and "no such task" in out.message


def test_refuses_bad_requests(bench, helper):
    bench.include("docs")
    drive, root = bench.new_drive()
    repo, docs = root / "SnapKeeper/repo", bench.src / "docs"
    link = bench.src / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), "C:\\Windows"], check=True,
                   capture_output=True)
    for sources, where, host in (
            (["C:\\Windows\\System32\\config"], repo, "h"), (["C:\\"], repo, "h"),
            ([link / "System32"], repo, "h"), ([str(docs) + "\\..\\docs"], repo, "h"),
            (["\\\\server\\share"], repo, "h"), ([], repo, "h"),
            ([docs], bench.tmp / "elsewhere", "h"), ([docs], repo, "h --password-command x")):
        with pytest.raises(Unavailable):
            helper.backup(where, host, sources, ["x"])
    assert not bench.engine.make_restic(repo).snapshots()
    link.rmdir()


def test_user_keeps_access_to_what_the_helper_writes(bench):
    from snapkeeper.helper import _whoami, keep_access
    repo = bench.tmp / "repo"
    repo.mkdir()
    subprocess.run(["icacls", str(repo), "/inheritance:r", "/grant", "*S-1-5-18:(OI)(CI)F"],
                   check=True, capture_output=True)
    keep_access(repo)
    keep_access(repo)
    (repo / "new").write_text("x")
    shown = subprocess.run(["icacls", str(repo / "new")], capture_output=True, text=True).stdout
    assert _whoami()[0].lower() + ":(i)(f)" in shown.lower()
