import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QStyle, QStyleOptionViewItem

from snapkeeper import firstrun
from snapkeeper.paths import key
from snapkeeper.ui.drives import NewDrive
from snapkeeper.ui.folders import BoxDelegate
from snapkeeper.ui.replace import ReplaceDialog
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
    wait(w, lambda: photos().text(1) == "4.9 KB")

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
    assert photos().text(3) == "4.9 KB" and photos().text(4) and photos().text(5)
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
    assert w.restore.dates.topLevelItemCount() == 2
    w.restore.dates.setCurrentItem(w.restore.dates.topLevelItem(1))
    w.restore.tree.setCurrentItem(w.restore.tree.topLevelItem(0))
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
    answers, notes = [False, True], []

    def answer(dialog):
        row = dialog.tree.topLevelItem(0)
        notes.append((dialog.tree.topLevelItemCount(), row.text(0), row.text(3)))
        return ReplaceDialog.DialogCode(answers.pop(0))
    monkeypatch.setattr(ReplaceDialog, "exec", answer)
    run(w, w.restore.go)
    assert a.read_text() == "newer" and len(answers) == 1
    run(w, w.restore.go)
    assert a.read_text() == "one" and not answers
    assert notes == [(1, str(a), "Yours is newer, and in no backup")] * 2
    saved, = (bench.tmp / "home/SnapKeeper Restored").rglob("a.txt")
    assert saved.read_text() == "newer" and "Replaced " in str(saved)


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
    first = bench.backup(drive)
    bench.write("docs/sub/b.txt", "changed!")
    bench.write("docs/new.txt", "new")
    (bench.src / "docs/a.txt").unlink()
    second = bench.backup(drive)
    docs = str(bench.src / "docs")
    folders = [(docs + "\\skip", True, None), (docs + "\\sub", True, None)]
    assert [c[:3] for c in e.children(first, docs)] == folders + [(docs + "\\a.txt", False, 3)]
    assert [c[:3] for c in e.children(second, docs)] == folders + [(docs + "\\new.txt", False, 3)]
    assert [c[2] for s in (first, second) for c in e.children(s, docs + "\\sub")] == [3, 8]
    assert e.children(first) == [("C:\\", True, None, None)]
    sub, skip = e.folder_stats(docs + "\\sub"), e.folder_stats(docs + "\\skip")
    assert sub["bytes"] == 8 and 0 < sub["added"] < sub["stored"]
    assert skip["added"] == 0 < skip["stored"]
    assert e.folder_stats(docs)["stored"] == sum(
        r["added"] for s in e.snapshots() for r in e.folder_sizes(s["id"]))
    assert e.snapshots_with("docs") == {first, second} and e.snapshots_with("A.TXT") == {first}
    assert e.snapshots_with("new.t") == {second} and not e.snapshots_with("a%t")
    assert not e.search("a.txt", second) and e.search("a.txt", first)[0].size == 3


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
    assert not e.snapshots() and not e.snapshots_with("a.txt")
    assert not e.db.one("SELECT 1 FROM versions") and w.target.count() == 1
    w.drives.set_up(root, "", True)         # the backups are still on it
    wait(w, lambda: not w.jobs.busy)
    assert [s["id"] for s in e.snapshots()] == [snap] and e.snapshots_with("a.txt") == {snap}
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
    assert len(tab.chosen()) == 2 and tab.dates.topLevelItemCount() == 2
    tab.dates.setCurrentItem(tab.dates.topLevelItem(1))     # late.txt wasn't there yet
    assert len(tab.chosen()) == 1 and "1 item you chose isn't in this backup" in tab.note.text()
    tab.dates.setCurrentItem(tab.dates.topLevelItem(0))
    assert len(tab.chosen()) == 2 and "you chose" not in tab.note.text()
    late.unlink()
    (src / "docs/a.txt").unlink()
    tab.to_original.setChecked(True)
    run(w, tab.go)
    assert late.read_text() == "late" and (src / "docs/a.txt").read_text() == "one"


def test_sorting_the_folders(bench, window):
    from snapkeeper.ui.folders import LAST, NAME, SIZE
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
    assert usual == ["alpha", "docs", "photos", "zebra"]     # docs is undecided
    pick(tab, src / "zebra")
    assert click(NAME) == ["alpha", "docs", "photos", "zebra"]
    assert [i.text(NAME) for i in tab.tree.selectedItems()] == ["zebra"]
    assert tab.items[key(src)].isExpanded()
    assert click(NAME) == ["zebra", "photos", "docs", "alpha"]
    assert click(NAME) == usual
    assert click(SIZE)[0] == "photos"
    # Deciding keeps the order.
    assert click(NAME) == ["alpha", "docs", "photos", "zebra"]
    pick(tab, src / "docs")
    tab.exclude.click()
    assert names() == ["alpha", "docs", "photos", "zebra"]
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


def test_tick_boxes(bench, window, monkeypatch):
    w, tab, src = window, window.folders, bench.src
    on, part, off = (Qt.CheckState.Checked, Qt.CheckState.PartiallyChecked,
                     Qt.CheckState.Unchecked)

    def box(rel=""):
        return tab.items[key(src / rel)].checkState(0)

    def click(rel=""):
        item = tab.items[key(src / rel)]
        tab.tree.scrollToItem(item)
        w.app.processEvents()
        index = tab.tree.indexFromItem(item)
        option = QStyleOptionViewItem()
        tab.tree.initViewItemOption(option)
        option.rect = tab.tree.visualItemRect(item)
        option.rect.setRight(option.rect.left() + tab.tree.columnWidth(0) - 1)
        tab.tree.itemDelegateForColumn(0).initStyleOption(option, index)
        spot = tab.tree.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, tab.tree).center()
        QTest.mouseClick(tab.tree.viewport(), Qt.MouseButton.LeftButton, pos=spot)
        w.app.processEvents()
    answers = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))
    assert box() == box("docs") == off and "2 folders need" in tab.banner.text()
    red = lambda rel="": bool(tab.items[key(src / rel)].data(0, BoxDelegate.NEEDS_DECISION))
    assert red("docs") and red("photos") and not red()
    changes = []
    tab.changed.connect(lambda: changes.append(1))
    tab.items[key(src / "docs")].setExpanded(True)      # opening a folder decides nothing
    w.app.processEvents()
    assert not changes and "2 folders need" in tab.banner.text()

    click("docs")
    assert len(changes) == 1 and bench.engine.rules().own(src / "docs") == "include"
    assert box("docs") == box("docs/sub") == on and box() == part
    click("docs/sub")
    assert box("docs/sub") == off and box("docs") == part
    # A grey tick asks before it replaces what was decided inside.
    answers.append(QMessageBox.StandardButton.Cancel)
    click("docs")
    assert box("docs") == part and box("docs/sub") == off and not answers
    answers.append(QMessageBox.StandardButton.Yes)
    click("docs")
    assert box("docs") == box("docs/sub") == on and not answers
    assert bench.engine.rules().own(src / "docs/sub") is None
    click("docs")
    assert box("docs") == box("docs/sub") == off
    assert bench.engine.rules().own(src / "docs") == "exclude"
    assert not red("docs") and red("photos")
    assert "1 folder needs" in tab.banner.text()        # unticked, but photos is still undecided


def test_new_folders_show_up(bench, window, monkeypatch):
    w, tab, src = window, window.folders, bench.src
    bench.include("docs")
    w.refresh()
    tab.items[key(src / "docs")].setExpanded(True)

    def come_back():
        monkeypatch.setattr(w, "isActiveWindow", lambda: True)
        w.app.sendEvent(w, QEvent(QEvent.Type.ActivationChange))
        w.app.processEvents()
    come_back()
    same = tab.items[key(src / "docs")]
    come_back()
    assert tab.items[key(src / "docs")] is same      # nothing new: the tree is left alone
    (src / "Rename").mkdir()
    (src / "docs/new").mkdir()
    come_back()
    assert "2 folders need" in tab.banner.text() and key(src / "Rename") in tab.items
    assert tab.items[key(src / "docs/new")].checkState(0) == Qt.CheckState.Checked
    (src / "Rename").rename(src / "Renamed")
    come_back()
    assert key(src / "Renamed") in tab.items and key(src / "Rename") not in tab.items
    (src / "Renamed").rmdir()
    QTest.keyClick(w, Qt.Key.Key_F5)
    w.app.processEvents()
    assert key(src / "Renamed") not in tab.items


def test_restore_shows_each_backup_as_it_was(bench, window):
    w, src, tab = window, bench.src, window.restore
    assert "no backups yet" in tab.note.text()
    bench.include("docs")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    bench.write("docs/new.txt", "new")
    bench.write("docs/sub/b.txt", "longer now")
    (src / "docs/a.txt").unlink()
    bench.backup(drive)
    w.refresh()

    def row(path):
        return next((r for r in tab._rows() if r.path and key(r.path) == key(path)), None)

    def names(path):
        top = row(path)
        rows = [top.child(i) for i in range(top.childCount())]
        return [(r.text(0), r.text(1)) for r in rows if r.path]     # without the blanks
    for folder in [*reversed((src / "docs").parents), src / "docs", src / "docs/sub"]:
        row(folder).setExpanded(True)
    assert names(src / "docs") == [("sub", ""), ("new.txt", "3 bytes")]
    assert names(src / "docs/sub") == [("b.txt", "10 bytes")]
    newest, oldest = (tab.dates.topLevelItem(i) for i in range(2))
    tab.dates.setCurrentItem(oldest)            # the same folders are open, as they were then
    assert row(src / "docs/sub").isExpanded()
    assert names(src / "docs") == [("sub", ""), ("a.txt", "3 bytes")]
    assert names(src / "docs/sub") == [("b.txt", "3 bytes")] and row(src / "docs/a.txt").text(2)
    row(src / "docs/sub/b.txt").setSelected(True)
    row(src / "docs/sub").setExpanded(False)
    w.refresh()                                 # still on the older one, still chosen
    assert tab.dates.currentItem() is tab.dates.topLevelItem(1)
    assert [key(p) for p in tab.chosen()] == [key(src / "docs/sub/b.txt")]
    run(w, tab.go)
    assert [p.read_text() for p in (bench.tmp / "home").rglob("b.txt")] == ["bee"]
    # A search lists only the backups that have a match.
    tab.search.setText("a.txt")
    tab.refresh()
    assert tab.dates.topLevelItemCount() == 1 and tab.tree.topLevelItemCount() == 1
    tab.search.setText("nowhere")
    tab.refresh()
    assert not tab.tree.topLevelItemCount() and "No backup has" in tab.note.text()
    tab.search.clear()
    tab.refresh()
    assert tab.dates.topLevelItemCount() == 2 and row(src / "docs/new.txt")
    row("C:\\").setSelected(True)
    assert "whole drive" in tab.note.text() and not tab.go.isEnabled()


def test_restore_compares_with_the_pc_now(bench, window, monkeypatch):
    w, src, tab = window, bench.src, window.restore
    bench.include("docs", "photos", "both")
    for rel in ("docs/same.txt", "docs/zed/z.txt", "both/x.txt", "both/calm/y.txt"):
        bench.write(rel, rel)
    bench.write("other/o.txt", "never included")
    drive, _ = bench.new_drive()
    bench.backup(drive)
    w.refresh()
    w.tabs.setCurrentWidget(tab)

    def settle():
        w.app.processEvents()
        wait(w, lambda: "Comparing" not in tab.legend.text())

    def pair(rel):
        return next(p for p in tab.pairs if key(p.path) == key(src / rel))

    def lines(rel):
        """(on the PC, in the backup, colour) for each line in a folder."""
        p = pair(rel)
        assert p.now.childCount() == p.then.childCount()
        out = []
        for i in range(p.now.childCount()):
            now, then = p.now.child(i), p.then.child(i)
            assert now.pair is then.pair
            status = tab._status(now.pair)
            for row in (now, then):       # blanks stay blank
                assert (row.background(0).color().alpha() == 45) == (
                    bool(row.text(0)) and status in ("added", "modified", "deleted"))
                assert row.icon(0).isNull() != bool(row.text(0))
            out.append((now.text(0), then.text(0), status))
        return out
    split = tab.tree.parentWidget()         # older to newer, left to right
    assert [split.widget(n) for n in range(3)] == [tab.dates, tab.tree, tab.now]
    settle()
    for folder in reversed((src / "docs").parents):
        next(p for p in tab.pairs if key(p.path) == key(folder)).now.setExpanded(True)
    assert pair("").then.isExpanded()
    assert lines("") == [("both", "both", None), ("docs", "docs", None),
                         ("other", "", "apart"), ("photos", "photos", None)]
    pair("docs").then.setExpanded(True)
    assert pair("docs").now.isExpanded()
    pair("docs").then.setExpanded(False)
    assert not pair("docs").now.isExpanded()
    pair("docs").now.setExpanded(True)
    assert {s for *_, s in lines("docs")} == {None}

    # Other programs use the Temp folder above, so only watch our own.
    before = pair("docs")
    tab.on_pc = {f: seen for f, seen in tab.on_pc.items() if key(f).startswith(key(src))}
    tab.look_again()
    assert pair("docs") is before                       # nothing new: now alone
    bench.write("docs/a.txt", "rather longer")
    bench.write("docs/new.txt", "new")
    bench.write("fresh/deep/f.txt", "f")
    bench.include("fresh")
    (src / "docs/zed/z.txt").unlink()
    (src / "docs/zed").rmdir()
    (src / "photos/p.jpg").unlink()
    (src / "photos").rmdir()
    tab.look_again()
    settle()
    assert lines("docs") == [("sub", "sub", None), ("", "zed", "deleted"), ("a.txt", "a.txt", "modified"),
                             ("new.txt", "", "added"), ("same.txt", "same.txt", None)]
    assert lines("") == [("both", "both", None), ("docs", "docs", "modified"),
                         ("fresh", "", "added"), ("other", "", "apart"), ("", "photos", "deleted")]
    # A folder that's on one side opens on both.
    pair("fresh").now.setExpanded(True)
    assert lines("fresh") == [("deep", "", "added")] and pair("fresh").then.isExpanded()
    pair("photos").then.setExpanded(True)
    assert lines("photos") == [("", "p.jpg", "deleted")] and pair("photos").now.isExpanded()
    # A change deep down colours the folders above it, though nothing on show changed.
    bench.write("both/calm/y.txt", "stirred")
    monkeypatch.setattr("snapkeeper.ui.restore.RECHECK", -1)
    tab.look_again()
    settle()
    assert lines("")[0] == ("both", "both", "modified")

    # Clicking on either side chooses both; what isn't in the backup can't be restored.
    tab.now.setCurrentItem(pair("docs/a.txt").now)
    assert [key(p) for p in tab.chosen()] == [key(src / "docs/a.txt")] and tab.go.isEnabled()
    tab.now.setCurrentItem(pair("docs/new.txt").now)
    assert not tab.chosen() and "isn't in this backup" in tab.note.text()
    assert not tab.go.isEnabled()
    tab.tree.setCurrentItem(pair("docs/same.txt").then)
    assert tab.now.selectedItems() == [pair("docs/same.txt").now]
    tab.tree.setCurrentItem(pair("photos").then)
    assert not tab.now.selectedItems()

    # Restoring something deleted puts it back, and clears the mark.
    tab.to_original.setChecked(True)
    run(w, tab.go)
    settle()
    assert (src / "photos/p.jpg").exists() and lines("photos") == [("p.jpg", "p.jpg", None)]
    assert lines("")[-1] == ("photos", "photos", None)

    # Search hits line up too.
    tab.search.setText("z.txt")
    tab.refresh()
    settle()
    hit, = [p for p in tab.pairs if not p.folder]
    assert not hit.now.text(0) and hit.then.path.endswith("z.txt") and tab._status(hit) == "deleted"


def test_differing(bench):
    from snapkeeper.compare import differing, look
    e, src = bench.engine, bench.src
    bench.write("docs/skip/no.txt", "no")
    bench.write("docs/skip/keep/yes.txt", "yes")
    bench.include("docs", "photos", "docs/skip/keep")
    e.set_rule(src / "docs/skip", "exclude")
    drive, _ = bench.new_drive()
    files = e.files_in(bench.backup(drive))
    assert len(files) == 4

    def found():
        base = key(src)
        got = differing(files, e.rules(), look)
        return {p[len(base):] for p in got if p.startswith(base)}
    assert found() == set()
    bench.write("docs/skip/more.txt", "excluded, so no difference")
    bench.write("loose/l.txt", "undecided, so no difference")
    (src / "docs/empty").mkdir()
    assert found() == set()
    bench.write("docs/skip/keep/yes.txt", "changed")
    assert found() == {"", "\\docs", "\\docs\\skip", "\\docs\\skip\\keep"}
    (src / "docs/skip/keep/yes.txt").unlink()
    (src / "docs/skip/keep").rmdir()
    assert found() == {"", "\\docs", "\\docs\\skip"}
    e.set_rule(src / "photos", "exclude")       # still compared: it's in the backup
    (src / "photos/p.jpg").unlink()
    assert "\\photos" in found()
    assert differing(files, e.rules(), look, lambda: True) is None


def test_splash_goes_away_by_itself(window, monkeypatch):
    from snapkeeper.ui import splash
    monkeypatch.setattr(splash, "SHOWN", 50)
    picture = splash.show()
    assert picture.isVisible() and picture.pixmap().deviceIndependentSize().toSize() == splash.SIZE
    wait(window, lambda: not picture.isVisible(), 5)
