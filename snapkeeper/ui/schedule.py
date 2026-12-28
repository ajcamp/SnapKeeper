"""Schedule tab: when backups run by themselves."""
from PySide6.QtCore import QTime
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QMessageBox, QTimeEdit, QVBoxLayout, QWidget)

from .. import autostart, schedule
from ..helper import HelperError
from ..health import now
from .common import RED


class ScheduleTab(QWidget):
    def __init__(self, engine, jobs):
        super().__init__()
        self.engine, self.jobs = engine, jobs
        self.connected = {}
        self.on = QCheckBox("Back up every day at")
        self.time = QTimeEdit()
        self.time.setDisplayFormat("HH:mm")
        row = QHBoxLayout()
        row.addWidget(self.on)
        row.addWidget(self.time)
        row.addStretch(1)
        note = QLabel("If the PC is off or the drive isn't plugged in at that time, the backup "
                      "runs as soon as both are ready.")
        note.setWordWrap(True)
        self.startup = QCheckBox("Start SnapKeeper when I sign in, out of the way in the tray")
        self.warning = QLabel(f"<span style='color:{RED}'>Without this, nothing is backed up or "
                              "checked until you open SnapKeeper yourself.</span>")
        settings = QGroupBox("Automatic backups")
        box = QVBoxLayout(settings)
        self.checks = QCheckBox("Check the backups on each drive once a week, and test-restore a "
                                "few files")
        box.addLayout(row)
        box.addWidget(note)
        box.addWidget(self.checks)
        box.addSpacing(8)
        box.addWidget(self.startup)
        box.addWidget(self.warning)
        self.open_files = QCheckBox("Also back up files that are open in other programs")
        self.open_files.setToolTip("Installs a small helper that reads them from a Windows shadow "
                                   "copy. Windows asks for administrator approval once.")
        self.open_files.setVisible(engine.helper is not None)
        box.addSpacing(8)
        box.addWidget(self.open_files)
        self.open_files.clicked.connect(self._helper)
        self.next = QGroupBox("What happens next")
        self.rows = QFormLayout(self.next)
        outer = QVBoxLayout(self)
        outer.addWidget(settings)
        outer.addWidget(self.next)
        outer.addStretch(1)
        self.on.toggled.connect(self._save)
        self.time.timeChanged.connect(self._save)
        self.checks.setChecked(engine.setting("checks", "on") == "on")
        self.checks.toggled.connect(
            lambda on: self.engine.set_setting("checks", "on" if on else "off"))
        self.startup.clicked.connect(self._startup)
        self.refresh()

    def _save(self, *_):
        self.engine.set_setting("schedule", "on" if self.on.isChecked() else "off")
        self.engine.set_setting("time", self.time.time().toString("HH:mm"))
        self.refresh()

    def _startup(self, on):
        autostart.enable(on)
        self.refresh()

    def _helper(self, on):
        def failed(exc):
            self.refresh()
            if not isinstance(exc, (HelperError, OSError)):
                raise exc
            QMessageBox.warning(self, "SnapKeeper", str(exc))
        if not self.jobs.run("Waiting for Windows approval",
                             lambda progress, cancel: self.engine.helper.install(remove=not on),
                             lambda _: self.refresh(), failed):
            self.refresh()

    def refresh(self, connected=None):
        if connected is not None:
            self.connected = connected
        for w in (self.on, self.time):      # a saved setup may have changed them
            w.blockSignals(True)
        self.on.setChecked(self.engine.setting("schedule", "on") == "on")
        self.time.setTime(QTime.fromString(
            self.engine.setting("time", schedule.DEFAULT_TIME), "HH:mm"))
        for w in (self.on, self.time):
            w.blockSignals(False)
        starts = autostart.enabled()
        self.startup.setChecked(starts)
        self.warning.setVisible(not starts)
        self.open_files.setChecked(bool(self.engine.helper and self.engine.helper.installed()))
        self.open_files.setEnabled(not self.jobs.busy)
        self.time.setEnabled(self.on.isChecked())
        while self.rows.rowCount():
            self.rows.removeRow(0)
        active = [d for d in self.engine.drives() if d["status"] == "active"]
        for d in active:
            self.rows.addRow(QLabel(f"<b>{d['name']}</b>"), QLabel(self.describe(d)))
        if not active:
            self.rows.addRow(QLabel("Set up a drive on the Drives tab first."))

    def describe(self, d):
        if not self.on.isChecked():
            return "Only when you click Back up now"
        if not self.engine.db.one("SELECT 1 FROM snapshots WHERE drive_id=?", d["id"]):
            return "Waiting for its first backup. Choose its folders, then click Back up now"
        clock = self.time.time().toString("HH:mm")
        if d["id"] not in self.connected:
            return f"The next time it is plugged in, or at {clock} if it was backed up that day"
        if d["id"] in schedule.due(self.engine, self.connected):
            return "In a moment"
        today = schedule.last_slot(clock, now()).date() != now().date()
        return f"{'Today' if today else 'Tomorrow'} at {clock}"
