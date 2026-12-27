"""The main window: a target and one button on top, the tabs below."""
import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QProgressBar, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from ..engine import CANCELLED, OK
from .common import RED, YELLOW, Jobs, Sizes, date_text, size_text
from .drives import DrivesTab
from .folders import FoldersTab
from .history import HistoryTab
from .restore import RestoreTab


class MainWindow(QMainWindow):
    def __init__(self, engine, home=None):
        super().__init__()
        self.engine = engine
        self.setWindowTitle("SnapKeeper")
        self.resize(1120, 720)
        self.connected, self.closing = {}, False
        self.jobs = Jobs(self)
        self.sizes = Sizes(engine.rules, self)

        self.target = QComboBox()
        self.target.setMinimumWidth(260)
        self.target.activated.connect(self._update)
        self.go = QPushButton("Back up now")
        self.go.setDefault(True)
        self.go.clicked.connect(self.backup)
        self.stop = QPushButton("Cancel")
        self.stop.clicked.connect(self._cancel)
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

        self.folders = FoldersTab(engine, self.sizes)
        self.drives = DrivesTab(engine, self.sizes, self.jobs)
        self.restore = RestoreTab(engine, self.jobs, home)
        self.history = HistoryTab(engine)
        self.tabs = QTabWidget()
        for tab, name in ((self.folders, "Folders"), (self.drives, "Drives"),
                          (self.restore, "Restore"), (self.history, "History")):
            self.tabs.addTab(tab, name)
        middle = QWidget()
        box = QVBoxLayout(middle)
        box.addLayout(top)
        box.addWidget(self.bar)
        box.addWidget(self.tabs, 1)
        self.setCentralWidget(middle)

        self.jobs.started.connect(self._started)
        self.jobs.progress.connect(self._progress)
        self.jobs.ended.connect(self._ended)
        self.folders.changed.connect(self._rules_changed)
        self.drives.changed.connect(self.refresh)
        self.restore.finished.connect(self._restored)
        self.poll = QTimer(self, interval=4000)
        self.poll.timeout.connect(self.look_for_drives)
        self.poll.start()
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
        self.history.refresh()
        self._fill_targets()

    def look_for_drives(self):
        if self.jobs.busy:
            return
        connected, clashes = self.engine.connected()
        if connected != self.connected or clashes != self.clashes:
            self.connected, self.clashes = connected, clashes
            self.drives.refresh(connected)
            self.restore.set_connected(connected)
            self._fill_targets()

    def _rules_changed(self):
        self.drives.refresh()
        self._update()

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
            text = f"<b>Please plug in {names}.</b>"
        elif not ready:
            text = "No folders are chosen for this drive yet."
        else:
            dates = [t for t in (self.engine.last_good(d["id"]) for d in active
                                 if pick in (None, d["id"])) if t]
            text = f"Last good backup: {date_text(max(dates))}" if dates else "No good backup yet."
            bad = [f"{d['name']}: {t}" for d in active if pick in (None, d["id"])
                   for t in [self.engine.trouble(d["id"])] if t]
            if bad:
                text += (f".  <b style='color:{RED}'>Latest backup had problems (see History). "
                         + "; ".join(bad) + "</b>")
        self.status.setText(text)

    # ---- jobs ----------------------------------------------------------------

    def backup(self):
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
        self.jobs.run("Backing up to " + ", ".join(n for _, n in chosen), work, self._backed_up)

    def _backed_up(self, outcomes):
        bad = [(n, o) for n, o in outcomes if o.status not in (OK, CANCELLED)]
        if bad:
            self.tabs.setCurrentWidget(self.history)
            self.status.setText(f"<b style='color:{RED}'>"
                                + " ".join(f"{n}: {o.message}." for n, o in bad) + "</b>")
        elif any(o.status == CANCELLED for _, o in outcomes):
            self.status.setText(f"<b style='color:{YELLOW}'>Cancelled.</b>")

    def _restored(self, out):
        if out.status == OK:
            self.status.setText(f"Restored. {out.message}.")
            self.offer_to_open(out.place)
        elif out.status != CANCELLED:
            self.tabs.setCurrentWidget(self.history)
            self.status.setText(f"<b style='color:{RED}'>Restore: {out.message}</b>")

    def offer_to_open(self, place):
        box = QMessageBox(QMessageBox.Icon.Information, "Restored",
                          f"Restored and checked.\n\n{place}", parent=self)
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
        for w in (self.go, self.target, self.folders, self.drives):
            w.setEnabled(False)
        self.restore.go.setEnabled(False)

    def _progress(self, msg):
        done = msg.get("percent_done", 0)
        self.bar.setRange(0, 1000)
        self.bar.setValue(int(done * 1000))
        text = f"{done:.0%}"
        if msg.get("drive"):
            text = f"Backing up to {msg['drive']}: {text}"
        moved = msg.get("bytes_done", msg.get("bytes_restored"))
        if msg.get("total_bytes"):
            text += f", {size_text(moved or 0)} of {size_text(msg['total_bytes'])}"
        left = msg.get("seconds_remaining")
        if left:
            text += f", about {left // 60 + 1} min left"
        if not self.jobs.cancel.is_set():
            self.status.setText(text)

    def _ended(self):
        self.bar.hide()
        self.stop.hide()
        for w in (self.target, self.folders, self.drives):
            w.setEnabled(True)
        if self.closing:
            self.close()
            return
        self.sizes.forget()
        self.refresh()

    def _cancel(self):
        self.jobs.cancel.set()
        self.stop.setEnabled(False)
        self.status.setText("Stopping…")

    def closeEvent(self, event):
        if self.jobs.busy:
            event.ignore()
            if not self.closing and QMessageBox.question(
                    self, "SnapKeeper", "Stop the current job and close?") \
                    == QMessageBox.StandardButton.Yes:
                self.closing = True
                self._cancel()
                if not self.jobs.busy:      # it ended while the question was up
                    self.close()
            return
        self.poll.stop()
        self.sizes.close()
        event.accept()
