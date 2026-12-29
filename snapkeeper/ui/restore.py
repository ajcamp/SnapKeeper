"""Restore tab: pick a backup, then files or folders in it."""
import ntpath
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFileIconProvider, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QSplitter, QTreeWidget, QVBoxLayout, QWidget)

from ..firstrun import RESTORED
from ..paths import is_within
from .common import RED, Row, date_text

LIMIT = 500


class RestoreTab(QWidget):
    finished = Signal(object)       # an Outcome

    def __init__(self, engine, jobs, home=None):
        super().__init__()
        self.engine, self.jobs = engine, jobs
        self.connected = {}
        self.wanted = set()         # what the user chose, even if this backup lacks it
        self.opened = {}            # is it a search?: folders left open
        self.text = ""              # the search being shown
        icons = QFileIconProvider()
        self.folder_icon = icons.icon(QFileIconProvider.IconType.Folder)
        self.file_icon = icons.icon(QFileIconProvider.IconType.File)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search every backup by file or folder name, or choose a backup below")
        self.search.setClearButtonEnabled(True)
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())

        self.dates = QTreeWidget()
        self.dates.setHeaderLabels(["1. Backup", "Drive", "Size"])
        self.dates.setRootIsDecorated(False)
        self.dates.setUniformRowHeights(True)
        self.dates.setAlternatingRowColors(True)
        self.dates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.dates.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dates.header().setStretchLastSection(False)
        self.dates.setColumnWidth(1, 225)
        self.dates.setColumnWidth(2, 80)
        self.dates.currentItemChanged.connect(self._show)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["2. What to restore from it", "Size", "Modified"])
        self.tree.headerItem().setToolTip(0, "Ctrl+click or Shift+click to choose several")
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(1, 80)
        self.tree.setColumnWidth(2, 170)
        self.tree.itemExpanded.connect(self._open)
        self.tree.itemCollapsed.connect(self._close)
        self.tree.itemSelectionChanged.connect(self._picked)
        split = QSplitter()
        split.addWidget(self.dates)
        split.addWidget(self.tree)
        split.setSizes([480, 520])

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
            for i in range(self.dates.topLevelItemCount()):
                self._name_drive(self.dates.topLevelItem(i))
            self._update()

    def backup(self):
        """The chosen backup's catalog row, or None."""
        row = self.dates.currentItem()
        return row.data(0, Row.PATH) if row else None

    def chosen(self):
        """The selected paths, leaving out any inside another selected one."""
        # A search can list a file twice: by itself, and in a folder that matched.
        paths = list(dict.fromkeys(i.path for i in self.tree.selectedItems() if i.path))
        return [p for p in paths if not any(p != q and is_within(p, q) for q in paths)]

    def _rows(self, parent=None):
        parent = parent or self.tree.invisibleRootItem()
        for i in range(parent.childCount()):
            yield parent.child(i)
            yield from self._rows(parent.child(i))

    def refresh(self):
        """Read the catalog again, keeping the chosen backup, open folders and
        the selection."""
        text = self.search.text().strip()
        if text != self.text:
            self.text = text
            self.opened.pop(True, None)
            self.wanted = {p.lower() for p in self.chosen()}
        old = self.backup()
        # Someone who hasn't chosen anything yet moves on to a newer backup.
        if old and not self.wanted and self.dates.currentItem() is self.dates.topLevelItem(0):
            old = None
        found = self.engine.snapshots_with(text) if text else None
        blocked = QSignalBlocker(self.dates)
        self.dates.clear()
        for r in self.engine.snapshots():
            if r["seq"] is None or (found is not None and r["id"] not in found):
                continue
            row = Row(self.dates, [date_text(r["time"])])
            row.setData(0, Row.PATH, dict(r))
            row.number(2, r["bytes"])
            self._name_drive(row)
            if self.dates.topLevelItemCount() == 1 or (old and r["id"] == old["id"]):
                self.dates.setCurrentItem(row)
        blocked.unblock()
        self._show()

    def _name_drive(self, row):
        r = row.data(0, Row.PATH)
        row.setText(1, r["drive_name"] + ("" if r["drive_id"] in self.connected
                                          else " (not connected)"))

    def _show(self, *_):
        """Show what the chosen backup holds, as it was then."""
        scroll = self.tree.verticalScrollBar().value()
        blocked = QSignalBlocker(self.tree)
        self.tree.clear()
        if self.backup():
            self._list()
        opened = self.opened.get(bool(self.text), ())
        for row in self._rows():        # rows added by _fill are visited too
            if not row.path:
                continue
            path = row.path.lower()
            if path in opened or not self.text and any(
                    p != path and is_within(p, path) for p in self.wanted):
                self._fill(row)
            if path in opened:
                row.setExpanded(True)
            if path in self.wanted:
                row.setSelected(True)
        blocked.unblock()
        self.tree.verticalScrollBar().setValue(scroll)
        self._update()

    def _list(self):
        snapshot = self.backup()["id"]
        if self.text:
            hits = self.engine.search(self.text, snapshot, LIMIT)
            seen = set()
            for f in hits:
                # Offer matching folders on the way down, as well as the file.
                parts = f.path.split("\\")
                for i in range(1, len(parts)):
                    path = "\\".join(parts[:i + 1])
                    if self.text.lower() in parts[i].lower() and path.lower() not in seen:
                        seen.add(path.lower())
                        if i < len(parts) - 1:
                            self._row(self.tree, path, True, path)
                        else:
                            self._row(self.tree, path, False, path, f.size, f.mtime)
            if len(hits) == LIMIT:
                Row(self.tree, [f"Only the first {LIMIT} matching files are shown"]).setDisabled(True)
        else:
            top = self.engine.children(snapshot)
            for path, folder, size, mtime in top:
                self._row(self.tree, path, folder, path, size, mtime)
            if len(top) == 1:
                self._fill(self.tree.topLevelItem(0))
                self.tree.topLevelItem(0).setExpanded(True)

    def _row(self, parent, path, folder, label, size=None, mtime=None):
        item = Row(parent, [label])
        item.setData(0, Row.PATH, path)
        item.setToolTip(0, path)
        item.setIcon(0, self.folder_icon if folder else self.file_icon)
        if folder:
            item.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.ShowIndicator)
        else:
            item.number(1, size)
            item.setText(2, date_text(mtime))
        return item

    def _fill(self, item):
        if not item.childCount():
            for path, folder, size, mtime in self.engine.children(self.backup()["id"], item.path):
                self._row(item, path, folder, ntpath.basename(path), size, mtime)

    def _open(self, item):
        self.opened.setdefault(bool(self.text), set()).add(item.path.lower())
        self._fill(item)

    def _close(self, item):
        self.opened.setdefault(bool(self.text), set()).discard(item.path.lower())

    def _picked(self):
        self.wanted = {p.lower() for p in self.chosen()}
        self._update()

    def _update(self, *_):
        for w in (self.where, self.browse):
            w.setEnabled(self.to_folder.isChecked())
        pick, paths = self.backup(), self.chosen()
        text, ready = "Choose files or folders to restore from this backup.", False
        if not pick:
            text = ("No backup has a file or folder with that name." if self.text
                    else "There are no backups yet.")
        elif any(ntpath.dirname(p) == p for p in paths):
            text = "A whole drive can't be restored in one go. Choose folders inside it."
        elif paths and pick["drive_id"] not in self.connected:
            text = f"<b style='color:{RED}'>Please plug in {pick['drive_name']}.</b>"
        elif paths:
            name = ntpath.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} items"
            ready = True
            text = (f"<b>{name}</b> can be restored once the current job finishes."
                    if self.jobs.busy else f"Ready to restore <b>{name}</b> as of "
                    f"{date_text(pick['time'])}, from {pick['drive_name']}.")
        here = {p.lower() for p in paths}
        gone = sum(p not in here for p in self.wanted)
        if pick and gone:
            text += (f" <b>{gone} item{'' if gone == 1 else 's'} you chose "
                     f"{'is' if gone == 1 else 'are'}n't in this backup.</b>")
        self.note.setText(text)
        self.go.setEnabled(ready and not self.jobs.busy)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Restore into", self.where.text())
        if path:
            self.where.setText(os.path.normpath(path))

    def confirm(self, paths):
        """Ask before replacing anything in its original place."""
        if len(paths) > 1:
            text = "\n".join(paths[:8]) + (f"\nand {len(paths) - 8} more" if len(paths) > 8 else "")
            return self._ask(f"These already exist:\n\n{text}\n\nThey will be replaced by the older "
                             "versions. Files that aren't in the backup are kept.")
        path = paths[0]
        what = ("Files in it that have changed since will be replaced by the older versions. "
                "Files that aren't in the backup are kept." if os.path.isdir(path)
                else "It will be replaced by the older version.")
        return self._ask(f"{path} already exists.\n\n{what}")

    def _ask(self, text):
        return QMessageBox.warning(
            self, "Replace what is there now?", f"{text}\n\nThis can't be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def restore(self):
        paths = self.chosen()
        snapshot = self.backup()["id"]
        target, overwrite = None, False
        if self.to_folder.isChecked():
            base = self.where.text().strip()
            if not ntpath.isabs(base) or not ntpath.splitdrive(base)[0]:
                QMessageBox.warning(self, "Restore", "Choose a full folder path to restore into.")
                return
            target = ntpath.join(base, f"{datetime.now():%Y-%m-%d %H.%M.%S}")
        else:
            there = [p for p in paths if os.path.lexists(p)]
            if there:
                if not self.confirm(there):
                    return
                overwrite = True

        def work(progress, cancel):
            return self.engine.restore(snapshot, paths, target, overwrite, progress, cancel)

        def then(out):
            out.place = target or ntpath.dirname(paths[0])
            self.finished.emit(out)
        what = ntpath.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} items"
        self.jobs.run(f"Restoring {what}", work, then)
