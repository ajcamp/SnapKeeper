"""The main window: a target and one button on top, the tabs below."""
import html
import os
import re
import time

from PySide6.QtCore import QEvent, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QProgressBar, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from .. import health, schedule
from ..engine import CANCELLED, FULL, OK
from .common import RED, YELLOW, Jobs, Sizes, date_text, progress_text, size_text
from .drives import DrivesTab
from .folders import FoldersTab
from .history import HistoryTab
from .restore import RestoreTab
from .schedule import ScheduleTab
from .setups import SetupsTab

SETTLE = 60         # seconds after starting before any automatic backup
SHOWN = 4           # issues listed in the window


class MainWindow(QMainWindow):
    health = Signal(list)       # the current issues, whenever they are checked
    succeeded = Signal(str, bool)       # a summary, and whether it was automatic

    def __init__(self, engine, home=None):
        super().__init__()
        self.engine = engine
        self.setWindowTitle("SnapKeeper")
        self.resize(1280, 720)
        self.connected, self.closing = {}, False
        self.tray, self.quitting = None, False
        self.issues, self.started = [], time.monotonic()
        self.jobs = Jobs(self)
        self.sizes = Sizes(engine.rules, self)

        self.target = QComboBox()
        self.target.setMinimumWidth(260)
        self.target.activated.connect(self._update)
        self.go = QPushButton("Back up now")
        self.go.setDefault(True)
        self.go.clicked.connect(self.backup)
        self.stop = QPushButton("Cancel")
        self.stop.clicked.connect(self.cancel)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Back up to"))
        top.addWidget(self.target)
        top.addWidget(self.go)
        top.addWidget(self.stop)
        top.addSpacing(12)
        top.addWidget(self.status, 1)

        self.folders = FoldersTab(engine, self.sizes, self.jobs, home)
        self.drives = DrivesTab(engine, self.sizes, self.jobs)
        self.restore = RestoreTab(engine, self.jobs, home)
        self.schedule = ScheduleTab(engine, self.jobs)
        self.setups = SetupsTab(engine, self.sizes)
        self.history = HistoryTab(engine)
        self.attention = QLabel()
        self.attention.setWordWrap(True)
        self.attention.linkActivated.connect(self.show_tab)
        self.tabs = QTabWidget()
        for tab, name in ((self.folders, "Folders"), (self.drives, "Drives"),
                          (self.restore, "Restore"), (self.schedule, "Schedule"),
                          (self.setups, "Setups"),
                          (self.history, "History")):
            self.tabs.addTab(tab, name)
        middle = QWidget()
        box = QVBoxLayout(middle)
        box.addLayout(top)
        box.addWidget(self.bar)
        box.addWidget(self.attention)
        box.addWidget(self.tabs, 1)
        self.setCentralWidget(middle)

        self.jobs.started.connect(self._started)
        self.jobs.progress.connect(self._progress)
        self.jobs.ended.connect(self._ended)
        self.folders.changed.connect(self._rules_changed)
        self.drives.changed.connect(self.refresh)
        self.drives.said.connect(self._said)
        self.setups.changed.connect(self.refresh)
        self.restore.finished.connect(self._restored)
        QShortcut(QKeySequence("F5"), self, self.reread)
        self.poll = QTimer(self, interval=4000)
        self.poll.timeout.connect(self.look_for_drives)
        self.poll.start()
        self.minute = QTimer(self, interval=60_000)
        self.minute.timeout.connect(self.tick)
        self.minute.start()
        self.bar.hide()
        self.stop.hide()
        self.refresh()

    # ---- keeping up to date --------------------------------------------------

    def refresh(self):
        """Something in the catalog changed."""
        self.connected, self.clashes = self.engine.connected()
        self.folders.refresh()
        self.drives.refresh(self.connected)
        self.restore.set_connected(self.connected)
        self.restore.refresh()
        self.schedule.refresh(self.connected)
        self.history.refresh()
        self._fill_targets()
        self.judge()

    def reread(self):
        """F5: read everything again, and measure folders again."""
        self.sizes.forget()
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            # They may have been making folders in Explorer.
            QTimer.singleShot(0, self, self.folders.look_again)
            QTimer.singleShot(0, self, self.restore.look_again)

    def look_for_drives(self):
        connected, clashes = self.engine.connected()
        if connected != self.connected or clashes != self.clashes:
            self.connected, self.clashes = connected, clashes
            self.drives.refresh(connected)
            self.restore.set_connected(connected)
            self._fill_targets()
            self.tick()

    def judge(self):
        """Work out how healthy the backups are, and tell everyone."""
        self.issues = health.check(self.engine, self.connected, self.clashes)
        colors = {health.BAD: RED, health.WARN: YELLOW}
        lines = [f"<span style='color:{colors[i.level]}'>●</span> {html.escape(i.text)} "
                 f"<a href='{i.tab}'>Show</a>" for i in self.issues[:SHOWN]]
        if len(self.issues) > SHOWN:
            lines.append(f"and {len(self.issues) - SHOWN} more")
        self.attention.setText("<br>".join(lines))
        self.attention.setVisible(bool(lines))
        self.health.emit(self.issues)

    def tick(self):
        """Once a minute, and when a drive comes or goes."""
        self.schedule.refresh(self.connected)
        self.judge()
        # Leave alone someone who is part way through something.
        if (self.jobs.busy or time.monotonic() - self.started < SETTLE or QApplication.activeModalWidget()
                or (self.isActiveWindow() and self.tabs.currentWidget() is self.restore)):
            return
        due = schedule.due(self.engine, self.connected)
        if due:
            self.backup(automatic=due)
            return
        check = schedule.checks_due(self.engine, self.connected)
        if check:
            self.drives.run_check(check[0])

    def show_tab(self, name):
        self.tabs.setCurrentWidget(getattr(self, name))

    def bring_up(self, tab=None):
        if isinstance(tab, str):
            self.show_tab(tab)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def plain_status(self):
        return html.unescape(re.sub("<[^>]*>", "", self.status.text().replace("<br>", "\n")))

    def _rules_changed(self):
        self.drives.refresh()
        self._update()
        self.judge()

    def _fill_targets(self):
        keep = self.target.currentData()
        self.target.clear()
        self.target.addItem("Every connected drive", None)
        for d in self.engine.drives():
            if d["status"] == "active":
                here = d["id"] in self.connected
                self.target.addItem(d["name"] + ("" if here else " (not connected)"), d["id"])
        self.target.setCurrentIndex(max(0, self.target.findData(keep) if keep else 0))
        self._update()

    def _targets(self):
        """The connected drives the button would back up to."""
        pick = self.target.currentData()
        return [d for d in self.engine.drives() if d["status"] == "active"
                and d["id"] in self.connected and pick in (None, d["id"])]

    def _update(self, *_):
        if self.jobs.busy:
            return
        active = [d for d in self.engine.drives() if d["status"] == "active"]
        pick = self.target.currentData()
        ready = [d for d in self._targets() if self.engine.drive_folders(d["id"])]
        self.go.setEnabled(bool(ready))
        if self.clashes:
            text = f"<b style='color:{RED}'>{self.clashes[0]}</b>"
        elif not active:
            text = "Set up a backup drive on the Drives tab to get started."
        elif not self._targets():
            names = " or ".join(d["name"] for d in active if pick in (None, d["id"]))
            text = (f"<b>Please plug in {names}.</b> If it has been erased or lost, remove it "
                    "on the Drives tab.")
        elif not ready:
            text = "No folders are chosen for this drive yet."
        else:
            dates = [t for t in (self.engine.last_good(d["id"]) for d in active
                                 if pick in (None, d["id"])) if t]
            text = f"Last good backup: {date_text(max(dates))}" if dates else "No good backup yet."
        self.status.setText(text)

    # ---- jobs ----------------------------------------------------------------

    def backup_from_tray(self):
        ready = [d["id"] for d in self.engine.drives() if d["status"] == "active"
                 and d["id"] in self.connected and self.engine.drive_folders(d["id"])]
        if ready:
            self.backup(automatic=ready)
        else:
            self.bring_up("drives")     # the status line there says what's missing

    def backup(self, _=False, automatic=None):
        """automatic: the drives to use, instead of what the window shows."""
        if self.jobs.busy:
            return
        if automatic is not None:
            chosen = [(d["id"], d["name"]) for d in self.engine.drives() if d["id"] in automatic]
        else:
            chosen = [(d["id"], d["name"]) for d in self._targets()
                      if self.engine.drive_folders(d["id"])]
        if not chosen:
            return

        def work(progress, cancel):
            outcomes = []
            for drive_id, name in chosen:
                if cancel.is_set():
                    break
                outcomes.append((name, self.engine.backup(
                    drive_id, lambda msg, name=name: progress({**msg, "drive": name}), cancel)))
            return outcomes
        self.jobs.run("Backing up to " + ", ".join(n for _, n in chosen), work,
                      lambda outcomes: self._backed_up(outcomes, automatic is not None))

    def _backed_up(self, outcomes, automatic=False):
        bad = [(n, o) for n, o in outcomes if o.status not in (OK, CANCELLED)]
        if bad:
            if not automatic:
                self.tabs.setCurrentWidget(self.history)
            self.status.setText(f"<b style='color:{RED}'>"
                                + " ".join(f"{n}: {o.message}." for n, o in bad) + "</b>")
            full = [n for n, o in bad if o.status == FULL]
            if full and not automatic:      # ask now, while they're here
                drive_id = next(d["id"] for d in self.engine.drives() if d["name"] == full[0])
                self.show_tab("drives")
                self.drives.select(drive_id)
                self.drives.make_room(drive_id)
        elif self.jobs.cancel.is_set():
            self.status.setText(f"<b style='color:{YELLOW}'>Cancelled.</b>")
        elif outcomes:
            lines = []
            for name, out in outcomes:
                snap = self.engine.db.one("SELECT * FROM snapshots WHERE id=?", out.snapshot_id)
                lines.append(f"{snap['files']:,} files are safe on {name} "
                             f"({size_text(snap['added'] or 0)} added)")
            self.succeeded.emit("\n".join(lines), automatic)

    def _said(self, text, bad):
        text = html.escape(text)
        self.status.setText(f"<b style='color:{RED}'>{text}</b>" if bad else text)

    def _restored(self, out):
        if out.status == OK:
            self.status.setText(f"Restored. {out.message}.")
            self.offer_to_open(out.place, out.message)
        elif out.status != CANCELLED or out.saved:
            self.tabs.setCurrentWidget(self.history)
            self.status.setText(f"<b style='color:{RED}'>Restore: {out.message}</b>")

    def offer_to_open(self, place, message):
        box = QMessageBox(QMessageBox.Icon.Information, "Restored",
                          f"Restored. {message}.\n\n{place}", parent=self)
        show = box.addButton("Open folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is show:
            os.startfile(place)

    def _started(self, label):
        self.status.setText(label + "…")
        self.bar.setRange(0, 0)     # busy, until the first progress report
        self.bar.show()
        self.stop.show()
        self.stop.setEnabled(True)
        # Everything else stays usable. A backup has already read its folder
        # list, so changes made now count from the next one.
        self.go.setEnabled(False)
        self.drives.set_busy(True)
        self.restore.set_connected(self.connected, force=True)
        self.schedule.refresh()

    def _progress(self, msg):
        done = msg.get("percent_done", 0)
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(done * 1000))
        text, warning = progress_text(msg)
        text = html.escape(text)
        if warning:
            text += f"<br><b style='color:{RED}'>{html.escape(warning)}</b>"
        if not self.jobs.cancel.is_set():
            self.status.setText(text)

    def _ended(self):
        self.bar.hide()
        self.stop.hide()
        self.drives.set_busy(False)
        if self.closing:
            self.close()
            return
        self.sizes.forget()
        self.refresh()

    def cancel(self):
        self.jobs.cancel.set()
        self.stop.setEnabled(False)
        self.status.setText("Stopping…")

    def showEvent(self, event):
        self.sizes.pause(False)
        super().showEvent(event)

    def hideEvent(self, event):
        self.sizes.pause(True)
        super().hideEvent(event)

    def quit(self):
        self.quitting = True
        if not self.close() and not self.closing:
            self.quitting = False       # they changed their mind

    def closeEvent(self, event):
        if self.tray and not self.quitting:
            event.ignore()
            self.hide()
            if not self.engine.setting("told_tray"):
                self.engine.set_setting("told_tray", "yes")
                self.tray.message("SnapKeeper is still running", "It carries on here in the tray. "
                                  "To see its color at a glance, drag the icon out next to the "
                                  "clock.")
            return
        if self.jobs.busy:
            event.ignore()
            if not self.closing and QMessageBox.question(
                    self, "SnapKeeper", "Stop the current job and close?") \
                    == QMessageBox.StandardButton.Yes:
                self.closing = True
                self.cancel()
                if not self.jobs.busy:      # it ended while the question was up
                    self.close()
            return
        self.poll.stop()
        self.minute.stop()
        self.sizes.close()
        self.restore.close_down()
        event.accept()
        if self.tray:
            self.tray.icon.hide()
            QApplication.quit()
