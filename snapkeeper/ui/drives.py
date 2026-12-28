"""Drives tab: the backup drives, and which folders go on each."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget)

from ..drives import DriveError, home, new_home
from ..engine import CANCELLED, OK, EngineError
from ..paths import key
from ..restic import ResticError, Stopped
from ..schedule import next_part
from .common import GREEN, GREY, RED, date_text, dot, size_text
from .room import RETIRE, MakeRoom

ID = Qt.ItemDataRole.UserRole


class NewDrive(QDialog):
    def __init__(self, volumes, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Set up a backup drive")
        self.volumes = volumes
        self.where = QComboBox()
        for root, total, free, name in volumes:
            text = f"{root}   {size_text(free)} free of {size_text(total)}"
            self.where.addItem(text + (f"   (already set up as {name})" if name else ""))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Something to write on the label, like Blue USB")
        self.name.setMinimumWidth(320)
        self.inside = QLineEdit()
        self.inside.setPlaceholderText("Optional, like @@SNAP_KEEPER")
        self.note = QLabel(wordWrap=True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("Drive", self.where)
        form.addRow("Name", self.name)
        form.addRow("Inside folder", self.inside)
        form.addRow(self.note)
        form.addRow(self.buttons)
        self.where.currentIndexChanged.connect(self._check)
        self.name.textChanged.connect(self._check)
        self.inside.textChanged.connect(self._check)
        self._check()

    def choice(self):
        """(root, name, True if already a SnapKeeper drive, folder to put it in)"""
        root, _, _, existing = self.volumes[self.where.currentIndex()]
        return root, self.name.text().strip(), existing is not None, self.inside.text()

    def _check(self):
        existing = self.choice()[2]
        self.name.setEnabled(not existing)
        self.inside.setEnabled(not existing)
        root = self.choice()[0]
        try:
            folder = home(root) if existing else new_home(root, self.inside.text())
            self.note.setText(f"Files already on the drive are left alone. Backups go in {folder}. "
                              "They have no password, so anyone holding the drive can read them.")
        except DriveError as exc:
            self.note.setText(str(exc))
            folder = None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            folder is not None and (existing or bool(self.name.text().strip())))


class DrivesTab(QWidget):
    changed = Signal()
    said = Signal(str, bool)        # how a job went, and whether it went badly

    def __init__(self, engine, sizes, jobs):
        super().__init__()
        self.engine, self.sizes, self.jobs = engine, sizes, jobs
        self.connected = {}
        self.icons = {c: dot(c) for c in (GREEN, GREY)}

        self.list = QListWidget()
        self.list.setMaximumWidth(280)
        self.list.currentItemChanged.connect(self._show)
        self.new = QPushButton("Set up a drive…")
        self.new.clicked.connect(self._new)
        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addWidget(self.new)

        self.remove = QPushButton("Remove this drive…")
        self.remove.clicked.connect(self._remove)
        left.addWidget(self.remove)

        self.check = QPushButton("Check the backups…")
        self.check.clicked.connect(self._check)
        self.room = QPushButton("Make room or retire…")
        self.room.clicked.connect(lambda: self.make_room())
        actions = QHBoxLayout()
        actions.addWidget(self.check)
        actions.addWidget(self.room)
        actions.addStretch(1)

        self.title, self.facts = QLabel(), QLabel()
        self.facts.setWordWrap(True)
        self.everything = QCheckBox("Everything that is included")
        self.everything.clicked.connect(self._everything)
        self.folders = QListWidget()
        self.folders.itemChanged.connect(self._ticked)
        self.fit = QLabel()
        self.fit.setWordWrap(True)
        self.group = QGroupBox("Back up to this drive")
        inner = QVBoxLayout(self.group)
        inner.addWidget(self.everything)
        inner.addWidget(self.folders, 1)
        inner.addWidget(self.fit)
        right = QVBoxLayout()
        right.addWidget(self.title)
        right.addWidget(self.facts)
        right.addLayout(actions)
        right.addWidget(self.group, 1)

        self.uncovered = QLabel()
        self.uncovered.setWordWrap(True)
        columns = QHBoxLayout()
        columns.addLayout(left)
        columns.addLayout(right, 1)
        box = QVBoxLayout(self)
        box.addWidget(self.uncovered)
        box.addLayout(columns, 1)
        sizes.measured.connect(self._measured)
        self.refresh({})

    def current(self):
        item = self.list.currentItem()
        return item.data(ID) if item else None

    def refresh(self, connected=None):
        if connected is not None:
            self.connected = connected
        keep = self.current()
        self.list.blockSignals(True)
        self.list.clear()
        for d in self.engine.drives():
            here = d["id"] in self.connected
            text = d["name"] + (f"  ({self.connected[d['id']]})" if here else "  (not connected)")
            if d["status"] == "retired":
                text += "  retired"
            item = QListWidgetItem(self.icons[GREEN if here else GREY], text, self.list)
            item.setData(ID, d["id"])
            if d["id"] == keep:
                self.list.setCurrentItem(item)
        if not self.list.currentItem() and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        missing = self.engine.uncovered()
        self.uncovered.setVisible(bool(missing) and self.list.count() > 0)
        self.uncovered.setText(f"<b style='color:{RED}'>Included, but not set to go on any drive:</b> "
                               + ", ".join(missing))
        self._show()

    def _show(self, *_):
        drive_id = self.current()
        self.group.setVisible(drive_id is not None)
        self.set_busy(self.jobs.busy)
        if drive_id is None:
            self.title.setText("<h3>No backup drives yet</h3>")
            self.facts.setText("Plug in a USB drive or card, then choose “Set up a drive…”.")
            return
        d = self.engine.drive(drive_id)
        self.title.setText(f"<h3>{d['name']}</h3>")
        snaps = self.engine.snapshots(drive_id)
        facts = [f"{size_text(d['free'])} free of {size_text(d['total'])}"
                 + ("" if drive_id in self.connected else f" when last seen, {date_text(d['last_seen'])}"),
                 f"{len(snaps)} snapshot{'' if len(snaps) == 1 else 's'}"]
        if snaps:
            facts.append(f"newest {date_text(snaps[0]['time'])}, oldest {date_text(snaps[-1]['time'])}")
        self.facts.setText("  ·  ".join(facts))
        self.group.setEnabled(d["status"] == "active")
        chosen = {key(f) for f in self.engine.drive_folders(drive_id)}
        self.everything.setChecked(bool(d["all_folders"]))
        self.folders.blockSignals(True)
        self.folders.clear()
        for root in self.engine.rules().top_roots():
            item = QListWidgetItem(self.folders)
            item.setData(ID, root)
            flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
            item.setFlags(flags if d["all_folders"] else flags | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(Qt.CheckState.Checked if key(root) in chosen
                               else Qt.CheckState.Unchecked)
        self.folders.blockSignals(False)
        self._update_sizes()

    def _measured(self, path):
        if any(key(self.folders.item(i).data(ID)) == key(path)
               for i in range(self.folders.count())):
            self._update_sizes()

    def _update_sizes(self):
        drive_id = self.current()
        if drive_id is None:
            return
        need, held, waiting = 0, 0, False
        self.folders.blockSignals(True)
        for i in range(self.folders.count()):
            item = self.folders.item(i)
            root = item.data(ID)
            size = self.sizes.get(root)
            item.setText(f"{root}    {'measuring…' if size is None else size_text(size)}")
            if item.checkState() == Qt.CheckState.Checked:
                waiting = waiting or size is None
                need += size or 0
        self.folders.blockSignals(False)
        d = self.engine.drive(drive_id)
        snaps = self.engine.snapshots(drive_id)
        held = sum(s["added"] or 0 for s in snaps)
        room = max(0, (d["free"] or 0) + held - self.engine.reserve(d["total"] or 0))
        if waiting:
            self.fit.setText("Measuring the chosen folders…")
        elif need > room:
            self.fit.setText(f"<b style='color:{RED}'>Probably won't fit:</b> {size_text(need)} chosen, "
                             f"but there is room for about {size_text(room)}. "
                             "Choose fewer folders for this drive.")
        else:
            self.fit.setText(f"{size_text(need)} chosen; room for about {size_text(room)}.")

    def _everything(self, on):
        drive_id = self.current()
        self.engine.set_drive_folders(drive_id, None if on else self.engine.drive_folders(drive_id))
        self.refresh()
        self.changed.emit()

    def _ticked(self, _):
        picked = [self.folders.item(i).data(ID) for i in range(self.folders.count())
                  if self.folders.item(i).checkState() == Qt.CheckState.Checked]
        self.engine.set_drive_folders(self.current(), picked)
        self.refresh()
        self.changed.emit()

    def set_busy(self, busy):
        """Setting up and removing drives wait for the current job."""
        self.new.setEnabled(not busy)
        drive_id = self.current()
        self.remove.setEnabled(not busy and drive_id is not None)
        here = not busy and drive_id in self.connected
        self.check.setEnabled(here and bool(self.engine.snapshots(drive_id)))
        self.room.setEnabled(here and self.engine.drive(drive_id)["status"] == "active")

    def select(self, drive_id):
        for i in range(self.list.count()):
            if self.list.item(i).data(ID) == drive_id:
                self.list.setCurrentRow(i)

    # ---- checking ------------------------------------------------------------

    def _check(self):
        box = QMessageBox(QMessageBox.Icon.Question, "Check the backups", "How thoroughly?\n\n"
                          "Quick reads back a tenth of the data and test-restores a few files. "
                          "SnapKeeper also does this by itself every week.\n\n"
                          "Full reads back everything, which can take hours on a slow drive.",
                          parent=self)
        quick = box.addButton("Quick", QMessageBox.ButtonRole.AcceptRole)
        full = box.addButton("Full", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() in (quick, full):
            self.run_check(self.current(), full=box.clickedButton() is full)

    def run_check(self, drive_id, full=False):
        """Verify a drive's backups, then test-restore a few files."""
        name = self.engine.drive(drive_id)["name"]

        def work(progress, cancel):
            done = [self.engine.verify(drive_id, cancel=cancel,
                                       part=None if full else next_part(self.engine, drive_id))]
            if done[0].status == OK and not cancel.is_set():
                done.append(self.engine.test_restore(drive_id))
            return done

        def then(done):
            bad = [o for o in done if o.status not in (OK, CANCELLED)]
            if bad:
                self.said.emit(f"Checking {name}: {bad[0].message}", True)
            elif done[-1].status == OK and len(done) == 2:
                self.said.emit(f"The backups on {name} are fine. " + ". ".join(
                    o.message for o in done) + ".", False)
        return self.jobs.run(f"Checking the backups on {name}", work, then)

    # ---- full drives ---------------------------------------------------------

    def make_room(self, drive_id=None):
        """Work out what could be freed, then ask. Nothing is removed before that."""
        drive_id = drive_id or self.current()
        name = self.engine.drive(drive_id)["name"]

        def work(progress, cancel):
            return [(snaps, freed, self.engine.only_copies(drive_id, [s["id"] for s in snaps]))
                    for snaps, freed in self.engine.ways_to_make_room(drive_id, cancel)]

        def then(ways):
            choice = self.ask_room(name, ways)
            if choice is None or self.jobs.busy:
                return
            if choice == RETIRE:
                try:
                    self.engine.retire_drive(drive_id)
                except (EngineError, DriveError, OSError) as exc:
                    self.said.emit(str(exc), True)
                self.changed.emit()
            else:
                self.jobs.run(f"Making room on {name}",
                              lambda progress, cancel: self.engine.make_room(drive_id, choice, cancel),
                              lambda out: self.said.emit(f"{name}: {out.message}", out.status != OK))

        def failed(exc):
            if isinstance(exc, Stopped):
                return
            if not isinstance(exc, (EngineError, DriveError, ResticError, OSError)):
                raise exc
            self.said.emit(f"{name}: {exc}", True)
        self.jobs.run(f"Working out what could be freed on {name}", work, then, failed)

    def ask_room(self, name, ways):
        dialog = MakeRoom(name, ways, self)
        return dialog.choice() if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _remove(self):
        drive_id = self.current()
        d, n = self.engine.drive(drive_id), len(self.engine.snapshots(drive_id))
        held = (f"SnapKeeper will forget the {n} snapshot{'s' if n > 1 else ''} on it, so you "
                "won't be able to search or restore them from here." if n
                else "It has no snapshots.")
        answer = QMessageBox.question(
            self, "Remove this drive?", f"Take {d['name']} off SnapKeeper's list?\n\n{held}\n\n"
            "Nothing on the drive itself is deleted. If its backups are still there, you can "
            "bring it back with “Set up a drive…”.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        # A scheduled backup can't start while the question is up, but check.
        if answer == QMessageBox.StandardButton.Yes and not self.jobs.busy:
            self.engine.forget_drive(drive_id)
            self.changed.emit()

    def _new(self):
        volumes = self.engine.new_volumes()
        if not volumes:
            QMessageBox.information(self, "Set up a backup drive",
                                    "No new drives found. Plug in a USB drive or card and try again.")
            return
        dialog = NewDrive(volumes, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_up(*dialog.choice())

    def set_up(self, root, name, existing, inside=""):
        def work(progress, cancel):
            return (self.engine.adopt_drive(root) if existing
                    else self.engine.add_drive(root, name, inside))

        def failed(exc):
            if not isinstance(exc, (EngineError, DriveError, ResticError, OSError)):
                raise exc
            QMessageBox.warning(self, "Couldn't set up the drive", str(exc))
        self.jobs.run(f"Setting up {root}", work, lambda _: self.changed.emit(), failed)
