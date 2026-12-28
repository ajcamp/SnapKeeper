from test_window import pick, run, wait, window  # noqa: F401 (window is a fixture)

from PySide6.QtWidgets import QApplication

from snapkeeper.ui import window as window_module
from snapkeeper.ui.tray import Tray


def add_tray(w):
    w.tray = Tray(w.engine, w)
    w.said = []
    w.tray.message = lambda title, text, level=0: w.said.append((title, text))
    w.isActiveWindow = lambda: False
    return w.tray


def test_colors_and_messages(bench, window):
    w = window
    tray = add_tray(w)
    assert tray.kind == "warn"              # no drive, undecided folders
    pick(w.folders, bench.src / "docs", bench.src / "photos")
    w.folders.include.click()
    drive, root = bench.new_drive()
    w.refresh()
    w.said.clear()
    kinds = []
    w.jobs.started.connect(lambda _: kinds.append(tray.kind))
    run(w, w.go)
    assert kinds == ["busy"] and tray.kind == "good"
    assert w.said.pop() == ("Backup complete", w.tray.icon.toolTip().split("complete. ")[1])
    tray.success.timeout.emit()
    tray.success.stop()
    w.tick()
    assert "healthy" in tray.icon.toolTip() and w.attention.isHidden()

    # A new folder is mentioned once.
    bench.write("surprise/x", "x")
    w.tick()
    w.tick()
    assert tray.kind == "warn" and len(w.said) == 1 and "surprise" in w.said[0][1]
    # Another one is news; deciding one of them isn't.
    bench.write("second/x", "x")
    w.tick()
    assert len(w.said) == 2
    bench.engine.set_rule(bench.src / "second", "exclude")
    w.tick()
    assert len(w.said) == 2

    # Red: at once, then again a day later, also after a restart.
    bench.volumes.free = 1
    w.backup_from_tray()
    wait(w, lambda: not w.jobs.busy)
    assert tray.kind == "bad" and "full" in w.said[-1][1] and len(w.said) == 3
    w.tick()
    assert len(w.said) == 3
    bench.engine.set_setting("reminded", "2020-01-01T00:00:00+00:00")
    w.tick()
    assert len(w.said) == 4 and w.said[-1][0] == "Backups have a problem"


def test_runs_when_due_and_hides_in_tray(bench, window, monkeypatch):
    w = window
    bench.engine.set_setting("checks", "off")       # those have their own test
    bench.include("docs", "photos")
    drive, root = bench.new_drive()
    bench.backup(drive)
    w.refresh()
    add_tray(w)
    bench.engine.db.do("UPDATE runs SET started='2020-01-01T00:00:00+00:00'")
    w.tick()
    assert not w.jobs.busy                  # still settling after start-up
    monkeypatch.setattr(window_module, "SETTLE", 0)
    quits = []
    monkeypatch.setattr(QApplication, "quit", lambda: quits.append(1))
    w.close()
    assert w.isHidden() and not quits and "still running" in w.said[-1][0]
    bench.volumes.plugged.clear()
    w.look_for_drives()
    assert not w.jobs.busy
    bench.volumes.plugged.append(root)      # plugging it in starts the backup
    w.look_for_drives()
    assert w.jobs.busy
    wait(w, lambda: not w.jobs.busy)
    assert len(bench.engine.snapshots()) == 2
    w.tick()
    assert not w.jobs.busy
    assert "at 12:00" in w.schedule.describe(bench.engine.drive(drive))
    w.bring_up("schedule")
    assert w.isVisible() and w.tabs.currentWidget() is w.schedule
    w.quit()
    assert quits


def test_green_after_success_even_with_folders_to_decide(bench, window):
    w = window
    tray = add_tray(w)
    bench.include("docs")               # photos stays undecided
    bench.new_drive()
    w.refresh()
    assert tray.kind == "warn"
    w.said.clear()
    run(w, w.go)
    assert tray.kind == "good" and "2 files are safe on Blue" in tray.icon.toolTip()
    assert [t for t, _ in w.said] == ["Backup complete"]
    w.tick()
    assert tray.kind == "good"
    tray.success.setInterval(1)         # time's up: back to what needs doing
    wait(w, lambda: tray.kind == "warn")
    # Automatic ones turn green without a message.
    tray.success.setInterval(60_000)
    w.backup(automatic=[d["id"] for d in bench.engine.drives()])
    wait(w, lambda: not w.jobs.busy)
    assert tray.kind == "good" and len(w.said) == 1
    # Bad news doesn't wait.
    w.drives.ask_room = lambda *_: None
    bench.volumes.free = 1
    run(w, w.go)
    assert tray.kind == "bad"
