"""Restore tab: this PC as it is now, next to what a chosen backup holds."""
import ntpath
import os
import stat
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFileIconProvider, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QSplitter, QTreeWidget, QVBoxLayout, QWidget)

from ..firstrun import RESTORED
from ..paths import is_within
from .common import GREY, RED, Row, date_text

LIMIT = 500
HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
NAME, SIZE, MODIFIED, SINCE = range(4)
DELETED, CHANGED = "Deleted", "Changed"
WHY = {DELETED: "It is no longer in this place on the PC",
       CHANGED: "The one on the PC now is different"}


def look(folder):
    """{lowercase name: (name, is_folder, size, mtime, worth showing)} of what
    is in a folder on this PC now, or None if that can't be told."""
    found = {}
    try:
        with os.scandir("\\\\?\\" + folder) as entries:
            for e in entries:
                info = e.stat(follow_symlinks=False)
                link = e.is_symlink() or e.is_junction()
                folder_too = e.is_dir()
                found[e.name.lower()] = (
                    e.name, folder_too, None if folder_too else info.st_size,
                    None if folder_too else info.st_mtime,
                    not link and info.st_file_attributes & HIDDEN != HIDDEN)
    except (FileNotFoundError, NotADirectoryError):
        return {} if os.path.exists(ntpath.splitdrive(folder)[0] + "\\") else None
    except OSError:
        return None
    return found


class RestoreTab(QWidget):
    finished = Signal(object)       # an Outcome

    def __init__(self, engine, jobs, home=None):
        super().__init__()
        self.engine, self.jobs = engine, jobs
        self.connected = {}
        self.wanted = set()         # what the user chose, even if this backup lacks it
        self.opened = {}            # is it a search?: folders left open
        self.text = ""              # the search being shown
        self.on_pc = {}             # folder: look(folder)
        self.kept = {}              # folder: what the chosen backup has in it
        self.now_rows, self.rows = {}, {}       # lowercase path: row, in each tree
        icons = QFileIconProvider()
        self.folder_icon = icons.icon(QFileIconProvider.IconType.Folder)
        self.file_icon = icons.icon(QFileIconProvider.IconType.File)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search every backup by file or folder name, or choose a backup on the right")
        self.search.setClearButtonEnabled(True)
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())

        self.now = self._make_tree(["On this PC now", "Size", "Modified"], (65, 85))
        self.now.headerItem().setToolTip(NAME, "Grey: not in the chosen backup\n"
                                               "Click something to find it in the backup")
        self.now.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.now.itemSelectionChanged.connect(self._picked_now)
        self.tree = self._make_tree(["In the chosen backup", "Size", "Modified", "Since then"],
                                    (65, 85, 75))
        self.tree.headerItem().setToolTip(NAME, "Choose what to restore here. Ctrl+click or "
                                                "Shift+click to choose several.")
        self.tree.headerItem().setToolTip(SINCE, "What has happened on the PC since this backup.\n"
                                                 "Open a folder to see what changed inside it.")
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._picked)
        for tree in (self.now, self.tree):
            tree.setIndentation(14)
            tree.itemExpanded.connect(self._open)
            tree.itemCollapsed.connect(self._close)
        self.dates = self._make_tree(["Backups", "Drive", "Size"], (125, 65))
        self.dates.setRootIsDecorated(False)
        self.dates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.dates.currentItemChanged.connect(self._show)
        split = QSplitter()
        for tree in (self.now, self.tree, self.dates):
            split.addWidget(tree)
        split.setSizes([410, 490, 350])
        split.setChildrenCollapsible(False)

        self.to_folder = QRadioButton("Into a new folder inside")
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

    @staticmethod
    def _make_tree(headers, widths):
        tree = QTreeWidget()
        tree.setHeaderLabels(headers)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(True)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in enumerate(widths, 1):
            tree.setColumnWidth(col, width)
        return tree

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.look_again)

    def look_again(self):
        """Show what has changed on the PC since the last look, if anything."""
        if self.isVisible():
            fresh = {folder: look(folder) for folder in self.on_pc}
            if fresh != self.on_pc:
                self.on_pc = fresh
                self._show()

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
        self.on_pc.clear()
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
        here = r["drive_id"] in self.connected
        row.setText(1, r["drive_name"])
        row.setToolTip(1, r["drive_name"] + ("" if here else " (not connected)"))
        row.setForeground(1, QBrush() if here else QColor(GREY))

    def _show(self, *_):
        """Show what the chosen backup holds, as it was then, and the PC now."""
        pick = self.backup()
        self.kept.clear()
        blocked = QSignalBlocker(self.now), QSignalBlocker(self.tree)
        scrolls = [(t, t.verticalScrollBar().value()) for t in (self.now, self.tree)]
        self.now.clear()
        self.tree.clear()
        self.now_rows, self.rows = {}, {}
        tops = self.engine.children(pick["id"]) if pick else []
        if False not in self.opened:    # the first time, open the drive if there's just one
            if tops:
                self.opened[False] = {tops[0][0].lower()} if len(tops) == 1 else set()
        for path, *_ in tops or [(os.environ.get("SystemDrive", "C:") + "\\",)]:
            self._row(self.now, path, True, path)
        self._reopen(self.now, self.opened.get(False, ()))
        if pick:
            self._list(tops)
        self._reopen(self.tree, self.opened.get(bool(self.text), ()),
                     () if self.text else self.wanted)
        for row in self._rows(self.tree.invisibleRootItem()):
            if row.path and row.path.lower() in self.wanted:
                row.setSelected(True)
        for b in blocked:
            b.unblock()
        for tree, value in scrolls:
            tree.verticalScrollBar().setValue(value)
        self._find_now(scroll=False)
        self._update()

    def _reopen(self, tree, opened, wanted=()):
        for row in self._rows(tree.invisibleRootItem()):    # visits rows added by _fill too
            if not row.path:
                continue
            path = row.path.lower()
            if path in opened or any(p != path and is_within(p, path) for p in wanted):
                self._fill(row)
            if path in opened:
                row.setExpanded(True)

    def _list(self, tops):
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
            for path, folder, size, mtime in tops:
                self._row(self.tree, path, folder, path, size, mtime)

    def _row(self, parent, path, folder, label, size=None, mtime=None):
        """Add a row. mtime is a time stamp on the PC, and a date in a backup."""
        item = Row(parent, [label])
        item.setData(0, Row.PATH, path)
        item.setIcon(0, self.folder_icon if folder else self.file_icon)
        tip = path
        if folder:
            item.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.ShowIndicator)
        else:
            item.number(SIZE, size)
        if item.treeWidget() is self.now:
            self.now_rows[path.lower()] = item
            if not folder:
                self._date(item, datetime.fromtimestamp(mtime))
            if self.backup() and not self._in_backup(path):
                for col in range(3):
                    item.setForeground(col, QColor(GREY))
                tip += "\nNot in this backup"
        else:
            self.rows.setdefault(path.lower(), item)
            if not folder:
                self._date(item, datetime.fromisoformat(mtime).astimezone())
            since = self._since(path, folder, size, mtime)
            if since:
                item.setText(SINCE, since)
                item.setForeground(SINCE, QColor(RED if since == DELETED else "#946200"))
                item.setToolTip(SINCE, WHY[since])
        item.setToolTip(0, tip)
        return item

    @staticmethod
    def _date(item, when):
        item.setText(MODIFIED, f"{when.day} {when:%b %Y}")
        item.setToolTip(MODIFIED, f"{when:%a} {when.day} {when:%b %Y %H:%M:%S}")

    def _look(self, folder):
        if folder not in self.on_pc:
            self.on_pc[folder] = look(folder)
        return self.on_pc[folder]

    def _children(self, folder):
        k = folder.lower()
        if k not in self.kept:
            self.kept[k] = self.engine.children(self.backup()["id"], folder)
        return self.kept[k]

    def _in_backup(self, path):
        parent = ntpath.dirname(path)
        if parent == path:
            return True
        k = parent.lower(), "names"
        if k not in self.kept:
            self.kept[k] = {c[0].lower() for c in self._children(parent)}
        return path.lower() in self.kept[k]

    def _since(self, path, folder, size, mtime):
        """What has happened to it on the PC since this backup, if anything."""
        parent, name = ntpath.split(path)
        there = self._look(parent) if name else None
        if there is None:
            return ""
        now = there.get(name.lower())
        if not now:
            return DELETED
        if folder or now[1]:
            return "" if folder == now[1] else CHANGED
        same = size == now[2] and abs(datetime.fromisoformat(mtime).timestamp() - now[3]) < 2
        return "" if same else CHANGED

    def _fill(self, item):
        if item.childCount():
            return
        if item.treeWidget() is self.now:
            there = [e for e in (self._look(item.path) or {}).values() if e[4]]
            for name, folder, size, mtime, _ in sorted(there, key=lambda e: (not e[1], e[0].lower())):
                self._row(item, ntpath.join(item.path, name), folder, name, size, mtime)
        else:
            for path, folder, size, mtime in self._children(item.path):
                self._row(item, path, folder, ntpath.basename(path), size, mtime)

    def _open(self, item):
        self._opened(item, True)

    def _close(self, item):
        self._opened(item, False)

    def _opened(self, item, on):
        """Remember it, and do the same in the other tree."""
        path, tree = item.path.lower(), item.treeWidget()
        left = tree is self.now
        opened = self.opened.setdefault(bool(self.text) and not left, set())
        (opened.add if on else opened.discard)(path)
        if on:
            self._fill(item)
        twin = None if self.text else (self.rows if left else self.now_rows).get(path)
        if twin and twin.isExpanded() != on:
            blocked = QSignalBlocker(twin.treeWidget())
            if on:
                self._fill(twin)
            twin.setExpanded(on)
            blocked.unblock()

    def _picked(self):
        self.wanted = {p.lower() for p in self.chosen()}
        self._find_now()
        self._update()

    def _find_now(self, scroll=True):
        """Point out on the left the one thing chosen in the backup."""
        blocked = QSignalBlocker(self.now)
        self.now.clearSelection()
        if len(self.wanted) == 1:
            path, = self.wanted
            above, folder = [], ntpath.dirname(path)
            while folder not in above:
                above.append(folder)
                folder = ntpath.dirname(folder)
            for folder in reversed(above if scroll else ()):
                row = self.now_rows.get(folder)
                if not row:
                    break
                self._fill(row)
                row.setExpanded(True)
                self.opened.setdefault(False, set()).add(folder)
            row = self.now_rows.get(path)
            if row:
                row.setSelected(True)
                if scroll:
                    self.now.scrollToItem(row)
        blocked.unblock()

    def _picked_now(self):
        """Something was clicked on the left: choose it in the backup."""
        picked = self.now.selectedItems()
        if not picked or self.text:     # a search lists only what matches
            return
        path = picked[0].path.lower()
        self.wanted = {path}
        blocked = QSignalBlocker(self.tree)
        self.tree.clearSelection()
        row = self.rows.get(path)
        if row:
            row.setSelected(True)
            self.tree.scrollToItem(row)
        blocked.unblock()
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
