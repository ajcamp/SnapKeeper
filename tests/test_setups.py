import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMessageBox

from snapkeeper import setups
from snapkeeper.engine import EngineError
from snapkeeper.paths import key
from test_window import pick, run, wait, window     # noqa: F401


def state(bench):
    s = setups.current(bench.engine)
    del s["saved"]
    return s


def test_save_change_and_recall(bench):
    e, src = bench.engine, bench.src
    bench.include("docs", "photos")
    e.set_rule(src / "docs/sub", "exclude")
    big, _ = bench.new_drive("Big")
    small, _ = bench.new_drive("Small")
    e.set_drive_folders(small, [src / "photos"])
    e.set_setting("time", "09:30")
    before = state(bench)
    since = e.db.one("SELECT since FROM rules WHERE path LIKE '%photos'")["since"]
    assert setups.save(e, " Usual ") == "Usual" and not setups.changes(e, "Usual")

    e.set_rule(src / "docs", "exclude")
    e.set_rule(src / "docs/sub", "undecided")
    e.set_rule(src / "new", "include")
    e.set_drive_folders(big, [])
    e.set_drive_folders(small, None)
    e.set_setting("schedule", "off")
    messed = state(bench)
    done = setups.use(e, "Usual")
    assert len(done.rules) == 3 and len(done.drives) == 2 and done.schedule == ("on", "09:30")
    assert state(bench) == before and not setups.changes(e, "Usual")
    assert e.db.one("SELECT since FROM rules WHERE path LIKE '%photos'")["since"] == since
    assert sorted(bench.names(bench.backup(big))) == ["docs/a.txt", "photos/p.jpg"]
    # And back again.
    setups.use(e, setups.PREVIOUS)
    assert state(bench) == messed
    assert setups.names(e) == ["Usual", setups.PREVIOUS]


def test_names(bench):
    e = bench.engine
    for bad in ("", "  ", setups.PREVIOUS.upper()):
        with pytest.raises(EngineError):
            setups.save(e, bad)
    setups.save(e, "Travel")
    bench.include("docs")
    assert setups.changes(e, "Travel")
    assert setups.save(e, "travel") == "Travel"     # the same one, replaced
    assert setups.names(e) == ["Travel"] and not setups.changes(e, "Travel")
    setups.delete(e, "Travel")
    assert not setups.names(e)
    with pytest.raises(EngineError):
        setups.use(e, "Travel")


def test_drives_that_came_and_went(bench):
    e, src = bench.engine, bench.src
    bench.include("docs", "photos")
    for name in ("Gone", "Again", "Kept"):
        e.set_drive_folders(bench.new_drive(name)[0], [src / "docs"])
    setups.save(e, "Old")
    ids = {d["name"]: d["id"] for d in e.drives()}
    e.forget_drive(ids["Gone"])
    e.retire_drive(ids["Kept"])
    e.forget_drive(ids["Again"])        # erased, and set up again under its old name
    root = bench.tmp / "erased"
    root.mkdir()
    bench.volumes.plugged.append(root)
    again = e.add_drive(root, "again")
    new, _ = bench.new_drive("New")
    done = setups.use(e, "Old")
    assert done.missing == ["Gone", "Kept"] and done.others == ["New"]
    assert [key(f) for f in e.drive_folders(again)] == [key(src / "docs")]
    assert e.drive(new)["all_folders"] and e.drive(ids["Kept"])["status"] == "retired"


def test_setups_tab(bench, window, monkeypatch):        # noqa: F811
    w, tab, src = window, window.setups, bench.src
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *_: (
        asked.append(text), QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Home <1>", True))
    assert not tab.use.isEnabled() and "Nothing saved" in tab.about.text()
    pick(w.folders, src / "docs", src / "photos")
    w.folders.include.click()
    drive, _ = bench.new_drive()
    w.refresh()
    w.tabs.setCurrentWidget(tab)
    tab.save.click()
    assert tab.list.currentItem().text() == "Home <1>  (in use)" and not tab.use.isEnabled()
    assert "Home &lt;1&gt;" in tab.about.text() and not asked

    # Today's trouble: a drive left with nothing ticked.
    bench.engine.set_drive_folders(drive, [])
    bench.engine.set_rule(src / "photos", "exclude")
    bench.engine.set_setting("time", "07:15")
    w.refresh()
    assert any("Not set to go" in i.text for i in w.issues)
    w.tabs.setCurrentWidget(w.folders)
    w.tabs.setCurrentWidget(tab)
    assert tab.current() == "Home <1>" and tab.use.isEnabled()
    tab.use.click()
    assert "photos" in asked[-1] and "Blue will get: everything" in asked[-1]
    assert not any("Not set to go" in i.text for i in w.issues)
    assert w.drives.everything.isChecked() and w.schedule.time.time().toString("HH:mm") == "12:00"
    assert w.folders.items[key(src / "photos")].checkState(0) == Qt.CheckState.Checked
    assert tab.list.count() == 2 and not tab.use.isEnabled()
    run(w, w.go)
    # Saying no changes nothing.
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_: QMessageBox.StandardButton.Cancel)
    tab.list.setCurrentRow(1)
    tab.use.click()
    tab.delete.click()
    assert bench.engine.drive(drive)["all_folders"] and tab.list.count() == 2
