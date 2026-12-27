import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from snapkeeper import firstrun
from snapkeeper.paths import key
from snapkeeper.ui.drives import NewDrive
from snapkeeper.ui.window import MainWindow


@pytest.fixture
def window(bench, monkeypatch):
    app = QApplication.instance() or QApplication([])
    bench.engine.watch(bench.src)
    monkeypatch.setattr(MainWindow, "offer_to_open", lambda self, place, message: None)
    w = MainWindow(bench.engine, home=bench.tmp / "home")
    w.app = app
    w.show()
    yield w
    wait(w, lambda: not w.jobs.busy)
    w.close()


def wait(w, ready, seconds=40):
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "timed out: " + w.status.text()
        w.app.processEvents()
        time.sleep(0.01)
    w.app.processEvents()


def pick(tab, *paths):
    tab.tree.clearSelection()
    for p in paths:
        tab.items[key(p)].setSelected(True)


def run(w, button):
    assert button.isEnabled(), w.status.text()
    button.click()
    assert w.jobs.busy
    wait(w, lambda: not w.jobs.busy)


def test_triage_to_backup_to_restore(bench, window):
    w, src = window, bench.src
    assert "2 folders need" in w.folders.banner.text()
    assert not w.go.isEnabled()
    pick(w.folders, src / "docs", src / "photos")
    w.folders.include.click()
    assert "decided" in w.folders.banner.text()
    photos = lambda: w.folders.items[key(src / "photos")]
    wait(w, lambda: photos().text(2) == "4.9 KB")

    root = bench.tmp / "usb"
    root.mkdir()
    bench.volumes.plugged.append(root)
    dialog = NewDrive(bench.engine.new_volumes())
    dialog.name.setText("Blue")
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    dialog.inside.setText("a/b")
    assert not ok.isEnabled() and "can't be used" in dialog.note.text()
    dialog.inside.setText("@@SNAP_KEEPER")
    assert ok.isEnabled() and "@@SNAP_KEEPER\\SnapKeeper" in dialog.note.text()
    w.drives.set_up(*dialog.choice())
    wait(w, lambda: not w.jobs.busy)
    assert (root / "@@SNAP_KEEPER/SnapKeeper/drive.json").exists()
    assert w.drives.list.count() == 1

    run(w, w.go)
    assert "Last good backup: Today" in w.status.text()
    assert photos().text(4) == "4.9 KB" and photos().text(5) and photos().text(6)
    assert w.history.list.topLevelItem(0).text(3) == "OK"

    # A new folder shows up as undecided.
    bench.write("surprise/x.txt", "x")
    w.refresh()
    assert "1 folder needs" in w.folders.banner.text()
    w.folders.only.setChecked(True)
    assert w.folders.tree.topLevelItemCount() == 1
    w.folders.only.setChecked(False)
    assert key(src / "docs") in w.folders.items     # the tree is still open

    # Search, choose the older version, restore into a new folder.
    bench.write("docs/a.txt", "newer text")
    run(w, w.go)
    w.tabs.setCurrentWidget(w.restore)
    w.restore.search.setText("a.txt")
    w.restore.refresh()
    w.restore.tree.setCurrentItem(w.restore.tree.topLevelItem(0))
    assert w.restore.dates.topLevelItemCount() == 2
    w.restore.dates.setCurrentItem(w.restore.dates.topLevelItem(1))
    run(w, w.restore.go)
    restored = list((bench.tmp / "home").rglob("a.txt"))
    assert [p.read_text() for p in restored] == ["one"]

    # The drive is unplugged: it is asked for by name.
    bench.volumes.plugged.clear()
    w.look_for_drives()
    assert "plug in Blue" in w.status.text() and not w.go.isEnabled()
    w.restore.tree.setCurrentItem(w.restore.tree.topLevelItem(0))
    assert "plug in Blue" in w.restore.note.text() and not w.restore.go.isEnabled()


def test_restore_in_place_asks_first(bench, window, monkeypatch):
    w = window
    bench.include("docs")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    a = bench.write("docs/a.txt", "newer")
    w.refresh()
    w.restore.search.setText("a.txt")
    w.restore.refresh()
    w.restore.tree.setCurrentItem(w.restore.tree.topLevelItem(0))
    w.restore.to_original.setChecked(True)
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: answers.pop(0))
    w.restore.go.click()
    assert not w.jobs.busy and a.read_text() == "newer"
    run(w, w.restore.go)
    assert a.read_text() == "one" and not answers


def test_choosing_folders_for_a_small_drive(bench, window):
    w = window
    bench.include("docs", "photos")
    drive, _ = bench.new_drive()
    w.refresh()
    tab = w.drives
    bench.volumes.free = bench.engine.reserve(bench.volumes.total) + 100
    bench.engine._note_usage(drive, None)
    tab.refresh()
    wait(w, lambda: "won't fit" in tab.fit.text())
    tab.everything.click()
    tab.folders.item(1).setCheckState(Qt.CheckState.Unchecked)
    assert bench.engine.drive_folders(drive) == [str(bench.src / "docs")]
    assert "photos" in tab.uncovered.text()
    wait(w, lambda: "won't fit" not in tab.fit.text() and "chosen;" in tab.fit.text())


def test_problems_are_shown(bench, window):
    w = window
    bench.include("docs", "gone")
    bench.new_drive()
    w.refresh()
    run(w, w.go)
    assert w.tabs.currentWidget() is w.history
    assert "problem" in w.status.text()
    w.refresh()     # and it stays visible until there's a good backup
    assert "had problems" in w.attention.text()
    assert w.history.problems.topLevelItem(0).text(0) == str(bench.src / "gone")


def test_cancel(bench, window):
    w = window
    for i in range(6):
        (bench.src / f"docs/big{i}.bin").write_bytes(os.urandom(60_000_000))
    bench.include("docs")
    bench.new_drive()
    w.refresh()
    w.go.click()
    w.stop.click()
    wait(w, lambda: not w.jobs.busy)
    assert "Cancelled" in w.status.text() and not bench.engine.snapshots()


def test_measure_and_browse(bench):
    e = bench.engine
    bench.write("docs/skip/big.bin", "x" * 900)
    bench.write("docs/skip/keep/k.txt", "kkkk")
    bench.include("docs", "docs/skip/keep")
    e.set_rule(bench.src / "docs/skip", "exclude")
    assert e.rules().measure(bench.src / "docs") == 3 + 3 + 4
    drive, _ = bench.new_drive()
    bench.backup(drive)
    bench.write("docs/sub/b.txt", "changed!")
    second = bench.backup(drive)
    docs = str(bench.src / "docs")
    assert e.children(docs) == [(docs + "\\skip", True), (docs + "\\sub", True),
                                (docs + "\\a.txt", False)]
    assert e.children() == [("C:\\", True)]
    sub, skip = e.folder_stats(docs + "\\sub"), e.folder_stats(docs + "\\skip")
    assert sub["bytes"] == 8 and 0 < sub["added"] < sub["stored"]
    assert skip["added"] == 0 < skip["stored"]
    assert e.folder_stats(docs)["stored"] == sum(
        r["added"] for s in e.snapshots() for r in e.folder_sizes(s["id"]))
    assert len(e.dates(docs)) == 2 and len(e.dates(docs + "\\a.txt")) == 1
    assert e.dates(docs)[0]["snapshot_id"] == second


def test_first_run_rules(bench, tmp_path):
    disk = tmp_path / "disk"
    home = disk / "Users" / "me"
    for d in ("@PHOTOS", "Windows", "Mystery"):
        (disk / d).mkdir(parents=True)
    (home / "AppData").mkdir(parents=True)
    (home / "Projects").mkdir()
    e = bench.engine
    firstrun.apply(e, disk, home)
    assert e.rules().top_roots() == [str(disk / "@PHOTOS")]
    assert e.undecided() == [str(disk / "Mystery"), str(home / "Projects")]
    e.set_rule(disk / "Mystery", "exclude")
    firstrun.apply(e, disk, home)       # only ever applies once
    assert e.undecided() == [str(home / "Projects")]


def test_window_stays_usable_during_a_backup(bench, window):
    w = window
    bench.include("docs")
    drive, root = bench.new_drive()
    bench.backup(drive)
    for i in range(6):
        (bench.src / f"docs/big{i}.bin").write_bytes(os.urandom(60_000_000))
    w.refresh()
    w.restore.search.setText("b.txt")
    w.restore.refresh()
    w.go.click()
    assert w.jobs.busy
    wait(w, lambda: bench.engine.db.one("SELECT 1 FROM runs WHERE status='running'"))
    time.sleep(1)                   # the backup has read its folder list
    # Look something up, and change what is included.
    w.restore.tree.setCurrentItem(w.restore.tree.topLevelItem(0))
    assert w.restore.dates.topLevelItemCount() == 1
    assert not w.restore.go.isEnabled() and "once the current job" in w.restore.note.text()
    assert w.folders.isEnabled() and w.drives.group.isEnabled() and not w.drives.new.isEnabled()
    pick(w.folders, bench.src / "photos")
    w.folders.include.click()
    w.tick()
    assert w.jobs.busy, "finished too soon to test anything"
    wait(w, lambda: not w.jobs.busy)
    assert all(n.startswith("docs/") for n in bench.names(bench.engine.snapshots()[0]["id"]))
    assert w.restore.chosen()[0].endswith("b.txt") and w.restore.go.isEnabled()
    run(w, w.go)
    assert "photos/p.jpg" in bench.names(bench.engine.snapshots()[0]["id"])


def test_progress_text():
    from snapkeeper.ui.common import progress_text
    gb = 1 << 30
    msg = {"drive": "Green", "percent_done": 0.11, "bytes_done": 3.4 * gb, "total_bytes": 32 * gb,
           "room": 1.9 * gb, "first": True}
    text, warning = progress_text(msg)
    assert text == "Backup size: 32.0 GB  ·  11% complete  ·  Room left on Green: 1.9 GB"
    assert "won't fit: 28.6 GB still to go" in warning
    assert not progress_text({**msg, "first": False})[1]
    assert not progress_text({**msg, "room": 40 * gb})[1]
    assert progress_text({"percent_done": 0.5, "bytes_restored": gb, "total_bytes": 2 * gb}) == (
        "Restore size: 2.0 GB  ·  50% complete", "")


def test_progress_reports_room(bench):
    for i in range(6):
        (bench.src / f"docs/big{i}.bin").write_bytes(os.urandom(60_000_000))
    bench.include("docs")
    drive, _ = bench.new_drive()
    seen = []
    bench.engine.backup(drive, seen.append)
    assert seen and seen[-1]["first"] and seen[-1]["room"] == 45 * (1 << 30)


def test_remove_a_drive(bench, window, monkeypatch):
    w, e = window, bench.engine
    bench.include("docs")
    drive, root = bench.new_drive()
    snap = bench.backup(drive)
    w.refresh()
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    w.drives.remove.click()
    assert w.drives.list.count() == 1
    w.drives.remove.click()
    assert w.drives.list.count() == 0 and not w.drives.remove.isEnabled()
    assert not e.snapshots() and not e.search("a.txt")
    assert not e.db.one("SELECT 1 FROM versions") and w.target.count() == 1
    w.drives.set_up(root, "", True)         # the backups are still on it
    wait(w, lambda: not w.jobs.busy)
    assert [s["id"] for s in e.snapshots()] == [snap] and e.search("a.txt")
    # A wiped drive can be removed while it is "missing", and its name reused.
    bench.volumes.plugged.clear()
    e.forget_drive(drive)
    assert bench.new_drive("Other")[0] and not e.db.one("SELECT 1 FROM drives WHERE name='Blue'")


def test_restore_several_at_once(bench, window):
    w, src = window, bench.src
    bench.write("photos/a.txt", "other a")
    bench.include("docs", "photos")
    bench.new_drive()
    w.refresh()
    run(w, w.go)
    late = bench.write("docs/late.txt", "late")
    run(w, w.go)
    tab = w.restore

    def select(text, *names):
        tab.search.setText(text)
        tab.refresh()
        tab.tree.clearSelection()
        for row in tab._rows():
            if row.path and row.path.endswith(names):
                row.setSelected(True)
    select("t", "docs\\a.txt", "photos\\a.txt", "docs\\sub\\b.txt")
    assert len(tab.chosen()) == 3 and tab.dates.topLevelItemCount() == 2
    assert "3 items" in tab.note.text()
    w.refresh()                         # nothing gets deselected behind their back
    assert len(tab.chosen()) == 3
    run(w, tab.go)
    got = sorted(p.read_text() for p in (bench.tmp / "home").rglob("*.txt"))
    assert got == ["bee", "one", "other a"] and w.history.list.topLevelItem(0).text(3) == "OK"
    select("t", "docs\\a.txt", "docs\\late.txt")
    assert tab.dates.topLevelItemCount() == 1       # only the second backup has both
    late.unlink()
    (src / "docs/a.txt").unlink()
    tab.to_original.setChecked(True)
    run(w, tab.go)
    assert late.read_text() == "late" and (src / "docs/a.txt").read_text() == "one"


def test_sorting_the_folders(bench, window):
    from snapkeeper.ui.folders import LAST, NAME, SIZE, STATE
    w, tab, src = window, window.folders, bench.src
    bench.write("alpha/x.txt", "x" * 9000)
    bench.write("zebra/x.txt", "x" * 100)
    for name, state in (("photos", "include"), ("alpha", "exclude"), ("zebra", "include")):
        bench.engine.set_rule(src / name, state)
    w.refresh()
    wait(w, lambda: all(tab.items[key(src / n)].text(SIZE) not in ("", "measuring…")
                        for n in ("photos", "zebra", "docs")), 10)

    def names():
        top = tab.items[key(src)]
        return [top.child(i).text(NAME) for i in range(top.childCount())]

    def click(col):
        tab.tree.header().sectionClicked.emit(col)
        return names()
    usual = names()
    assert usual == ["docs", "alpha", "photos", "zebra"]
    pick(tab, src / "zebra")
    assert click(STATE) == ["docs", "photos", "zebra", "alpha"]
    assert [i.text(NAME) for i in tab.tree.selectedItems()] == ["zebra"]
    assert tab.items[key(src)].isExpanded()
    assert click(STATE) == ["alpha", "zebra", "photos", "docs"]
    assert click(STATE) == usual
    assert click(SIZE)[0] == "photos"
    assert click(NAME) == ["alpha", "docs", "photos", "zebra"]
    assert click(NAME) == ["zebra", "photos", "docs", "alpha"]
    # Deciding keeps the order, and moves the row to its new group.
    click(STATE)
    pick(tab, src / "docs")
    tab.exclude.click()
    assert names() == ["photos", "zebra", "alpha", "docs"]
    # Folders opened later are sorted too, and never-backed-up ones come last.
    bench.write("photos/b/1.txt", "1")
    bench.write("photos/a/1.txt", "1")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    assert click(LAST)[:2] in (["photos", "zebra"], ["zebra", "photos"])
    click(NAME), click(NAME)
    photos = tab.items[key(src / "photos")]
    photos.setExpanded(True)
    assert [photos.child(i).text(NAME) for i in range(2)] == ["b", "a"]
