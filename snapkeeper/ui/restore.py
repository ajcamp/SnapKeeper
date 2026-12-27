"""Restore tab: pick a file or folder, then a date."""
import ntpath
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFileIconProvider, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QSplitter, QTreeWidget, QVBoxLayout, QWidget)

from ..firstrun import RESTORED
from .common import RED, Row, date_text, size_text

LIMIT = 500


class RestoreTab(QWidget):
    finished = Signal(object)       # an Outcome

    def __init__(self, engine, jobs, home=None):
        super().__init__()
        self.engine, self.jobs = engine, jobs
        self.connected = {}
        icons = QFileIconProvider()
        self.folder_icon = icons.icon(QFileIconProvider.IconType.Folder)
        self.file_icon = icons.icon(QFileIconProvider.IconType.File)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search every backup by file or folder name, or browse below")
        self.search.setClearButtonEnabled(True)
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["1. What to restore"])
        self.tree.setUniformRowHeights(True)
        self.tree.itemExpanded.connect(self._fill)
        self.tree.currentItemChanged.connect(self._picked)
        self.dates = QTreeWidget()
        self.dates.setHeaderLabels(["2. From when", "Drive", "Size"])
        self.dates.setRootIsDecorated(False)
        self.dates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.dates.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dates.header().setStretchLastSection(False)
        self.dates.setColumnWidth(1, 170)
        self.dates.setColumnWidth(2, 90)
        self.dates.currentItemChanged.connect(self._update)
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(self.dates)
        split.setSizes([500, 450])

        self.to_folder = QRadioButton("3. Into a new folder inside")
        self.to_folder.setChecked(True)
        self.to_original = QRadioButton("Back where it came from")
        self.to_folder.toggled.connect(self._update)
        self.where = QLineEdit(str(Path(home or Path.home()) / RESTORED))
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self._browse)
        place = QHBoxLayout()
        place.addWidget(self.to_folder)
        place.addWidget(self.where, 1)
        place.addWidget(self.browse)
        place.addWidget(self.to_original)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.go = QPushButton("Restore")
        self.go.clicked.connect(self.restore)
        last = QHBoxLayout()
        last.addWidget(self.note, 1)
        last.addWidget(self.go)

        box = QVBoxLayout(self)
        box.addWidget(self.search)
        box.addWidget(split, 1)
        box.addLayout(place)
        box.addLayout(last)
        self.refresh()

    def set_connected(self, connected, force=False):
        if force or connected != self.connected:
            self.connected = connected
            self._picked()

    def _rows(self, parent=None):
        parent = parent or self.tree.invisibleRootItem()
        for i in range(parent.childCount()):
            yield parent.child(i)
            yield from self._rows(parent.child(i))

    def refresh(self):
        """Read the catalog again, keeping open folders and the selection."""
        opened = {r.path for r in self._rows() if r.isExpanded()}
        current = self.tree.currentItem().path if self.tree.currentItem() else None
        chosen = self.dates.currentItem()
        chosen = chosen.data(0, Row.PATH)["snapshot_id"] if chosen else None
        scroll = self.tree.verticalScrollBar().value()
        self.tree.blockSignals(True)
        self._list()
        for row in self._rows():        # rows added by _fill are visited too
            if row.path in opened:
                self._fill(row)
                row.setExpanded(True)
            if current and row.path == current:
                self.tree.setCurrentItem(row)
        self.tree.blockSignals(False)
        self.tree.verticalScrollBar().setValue(scroll)
        self._picked(keep=chosen)

    def _list(self):
        self.tree.clear()
        text = self.search.text().strip()
        if text:
            hits = self.engine.search(text, LIMIT)
            seen = set()
            for path in hits:
                # Offer matching folders on the way down, as well as the file.
                parts = path.split("\\")
                for i in range(1, len(parts)):
                    folder = "\\".join(parts[:i + 1])
                    if text.lower() in parts[i].lower() and folder.lower() not in seen:
                        seen.add(folder.lower())
                        self._row(self.tree, folder, i < len(parts) - 1, folder)
            if len(hits) == LIMIT:
                Row(self.tree, [f"Only the first {LIMIT} matching files are shown"]).setDisabled(True)
        else:
            top = self.engine.children()
            for path, folder in top:
                self._row(self.tree, path, folder, path)
            if len(top) == 1:
                self._fill(self.tree.topLevelItem(0))
                self.tree.topLevelItem(0).setExpanded(True)

    def _row(self, parent, path, folder, label):
        item = Row(parent, [label])
        item.setData(0, Row.PATH, path)
        item.setIcon(0, self.folder_icon if folder else self.file_icon)
        if folder:
            item.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.ShowIndicator)
        return item

    def _fill(self, item):
        if not item.childCount():
            for path, folder in self.engine.children(item.path):
                self._row(item, path, folder, ntpath.basename(path))

    def _picked(self, *_, keep=None):
        old = self.dates.currentItem()
        old = keep or (old.data(0, Row.PATH)["snapshot_id"] if old else None)
        self.dates.clear()
        item = self.tree.currentItem()
        # A whole drive letter can't be restored in one go.
        if item and item.path and ntpath.dirname(item.path) != item.path:
            for i, r in enumerate(self.engine.dates(item.path)):
                here = r["drive_id"] in self.connected
                row = Row(self.dates, [date_text(r["time"]),
                                       r["drive_name"] + ("" if here else " (not connected)")])
                row.setData(0, Row.PATH, dict(r))
                row.number(2, r["size"])
                if i == 0 or r["snapshot_id"] == old:
                    self.dates.setCurrentItem(row)
        self._update()

    def _update(self, *_):
        for w in (self.where, self.browse):
            w.setEnabled(self.to_folder.isChecked())
        row = self.dates.currentItem()
        text, ready = "Choose a file or folder, then a date.", False
        if row:
            pick = row.data(0, Row.PATH)
            if pick["drive_id"] in self.connected:
                name = ntpath.basename(self.tree.currentItem().path)
                ready = True
                text = (f"<b>{name}</b> can be restored once the current job finishes."
                        if self.jobs.busy else f"Ready to restore <b>{name}</b> from {pick['drive_name']}.")
            else:
                text = f"<b style='color:{RED}'>Please plug in {pick['drive_name']}.</b>"
        self.note.setText(text)
        self.go.setEnabled(ready and not self.jobs.busy)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Restore into", self.where.text())
        if path:
            self.where.setText(os.path.normpath(path))

    def confirm(self, path):
        """Ask before replacing anything in its original place."""
        what = ("Files in it that have changed since will be replaced by the older versions. "
                "Files that aren't in the backup are kept." if os.path.isdir(path)
                else "It will be replaced by the older version.")
        return QMessageBox.warning(
            self, "Replace what is there now?", f"{path} already exists.\n\n{what}\n\n"
            "This can't be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def restore(self):
        path = self.tree.currentItem().path
        snapshot = self.dates.currentItem().data(0, Row.PATH)["snapshot_id"]
        target, overwrite = None, False
        if self.to_folder.isChecked():
            base = self.where.text().strip()
            if not ntpath.isabs(base) or not ntpath.splitdrive(base)[0]:
                QMessageBox.warning(self, "Restore", "Choose a full folder path to restore into.")
                return
            target = ntpath.join(base, f"{datetime.now():%Y-%m-%d %H.%M.%S}")
        elif os.path.lexists(path):
            if not self.confirm(path):
                return
            overwrite = True

        def work(progress, cancel):
            return self.engine.restore(snapshot, [path], target, overwrite, progress, cancel)

        def then(out):
            out.place = target or ntpath.dirname(path)
            self.finished.emit(out)
        self.jobs.run(f"Restoring {ntpath.basename(path)}", work, then)
