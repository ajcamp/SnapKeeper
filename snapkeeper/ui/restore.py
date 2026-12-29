"""Restore tab: what a chosen backup holds, next to this PC as it is now."""
import ntpath
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFileIconProvider, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QSplitter, QTreeWidget, QVBoxLayout, QWidget)

from ..drives import DriveError
from ..engine import EngineError
from ..compare import Entry, differing, look, same_file
from ..firstrun import RESTORED
from ..paths import is_within
from ..restic import ResticError, Stopped
from ..rules import INCLUDE
from .common import GREEN, GREY, RED, Row, date_text
from .replace import ReplaceDialog

LIMIT = 500
NAME, SIZE, MODIFIED = range(3)
RECHECK = 60        # seconds before looking through the whole PC again

# How a row differs: what has happened on the PC since the backup.
ADDED, CHANGED, DELETED, APART = "added", "modified", "deleted", "apart"
COLORS = {ADDED: GREEN, CHANGED: "#f7cc00", DELETED: RED}
SIGNS = {ADDED: "+", CHANGED: "~", DELETED: "\u2212"}
WHY = {ADDED: "New on the PC: not in this backup",
       CHANGED: "Changed on the PC since this backup",
       DELETED: "No longer in this place on the PC",
       APART: "Not in this backup"}


def marked(icon, status, ratio=2):
    """The icon, with a coloured sign (or the space for one) in front."""
    pix = QPixmap(QSize(36, 16) * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if status in COLORS:
        p.setBrush(QColor(COLORS[status]))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(1, 1, 14, 14), 3, 3)
        font = p.font()
        font.setPixelSize(14)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QPen(QColor("white" if status != CHANGED else "black")))
        p.drawText(QRectF(1, 0, 14, 14), Qt.AlignmentFlag.AlignCenter, SIGNS[status])
    p.drawPixmap(20, 0, icon.pixmap(QSize(16, 16), ratio))
    p.end()
    return QIcon(pix)


def tint(status):
    color = QColor(COLORS[status])
    color.setAlpha(45)
    return color


def look_like(drive):
    """An Entry for a drive letter, or None if there's no such drive now."""
    return Entry(drive, True, None, None, False, False) if os.path.exists(drive) else None


class Pair:
    """One line across both trees: a file or folder in the backup (then)
    and on the PC (now). The side without it has a blank row."""
    def __init__(self, path, folder, entry, kept, known):
        self.path, self.folder = path, folder
        self.entry = entry      # on the PC: compare.Entry, or None
        self.kept = kept        # in the backup: (size, mtime), or None
        self.known = known      # could the PC be read?
        self.then = self.now = None


class Comparer(QObject):
    """Looks through the PC on another thread for the folders that differ from
    a backup."""
    done = Signal(object, object)       # snapshot id, folders (None: gave up)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.threads, self.stop = [], threading.Event()
        self.disk = {}                  # what was seen on the PC

    def start(self, snapshot_id, rules, fresh):
        self.stop.set()                 # an earlier one ends by itself
        self.stop = stop = threading.Event()
        if fresh:
            self.disk = {}
        disk = self.disk

        def seen(folder):
            if folder not in disk:
                disk[folder] = look(folder)
            return disk[folder]

        def work():
            found = None
            try:
                found = differing(self.engine.files_in(snapshot_id), rules, seen, stop.is_set)
            finally:
                if not stop.is_set():
                    self.done.emit(snapshot_id, found)
        thread = threading.Thread(target=work, daemon=True)
        self.threads = [t for t in self.threads if t.is_alive()] + [thread]
        thread.start()

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(10)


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
        self.pairs = []             # every line of the two trees
        self.differs = {}           # snapshot id: the folders that differ inside
        self.rules, self.looked = engine.rules(), -RECHECK
        self.comparer = Comparer(engine, self)
        self.comparer.done.connect(self._compared)
        icons = QFileIconProvider()
        self.folder_icon = icons.icon(QFileIconProvider.IconType.Folder)
        self.file_icon = icons.icon(QFileIconProvider.IconType.File)
        self.icons = {(folder, status): marked(self.folder_icon if folder else self.file_icon, status)
                      for folder in (True, False) for status in (None, ADDED, CHANGED, DELETED, APART)}

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search every backup by file or folder name, or choose a backup on the left")
        self.search.setClearButtonEnabled(True)
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())

        self.now = self._make_tree(["On this PC now", "Size", "Modified"], (65, 85))
        self.now.headerItem().setToolTip(NAME, "Grey: not in this backup, and not chosen for backup")
        self.now.itemSelectionChanged.connect(self._picked_now)
        self.tree = self._make_tree(["In the chosen backup", "Size", "Modified"], (65, 85))
        self.tree.headerItem().setToolTip(NAME, "Choose what to restore here. Ctrl+click or "
                                                "Shift+click to choose several.")
        self.tree.itemSelectionChanged.connect(self._picked)
        for tree in (self.now, self.tree):
            tree.setIndentation(14)
            tree.setIconSize(QSize(36, 16))
            tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            tree.itemExpanded.connect(self._open)
            tree.itemCollapsed.connect(self._close)
        # The same lines are in both, so they scroll as one.
        left, right = self.now.verticalScrollBar(), self.tree.verticalScrollBar()
        left.valueChanged.connect(right.setValue)
        right.valueChanged.connect(left.setValue)
        self.dates = self._make_tree(["Backups", "Drive", "Size"], (125, 65))
        self.dates.setRootIsDecorated(False)
        self.dates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.dates.currentItemChanged.connect(self._switch)
        split = QSplitter()
        for tree in (self.dates, self.tree, self.now):     # older to newer
            split.addWidget(tree)
        split.setSizes([350, 450, 450])
        split.setChildrenCollapsible(False)

        self.legend = QLabel()
        self.to_folder = QRadioButton("Into a new folder inside")
        self.to_folder.setChecked(True)
        self.to_original = QRadioButton("Back where it came from")
        self.to_folder.toggled.connect(self._update)
        self.home = Path(home or Path.home()) / RESTORED
        self.where = QLineEdit(str(self.home))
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
        box.addWidget(self.legend)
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
        if not self.isVisible():
            return
        rules = self.engine.rules()
        fresh = {folder: look(folder) for folder in self.on_pc}
        changed = fresh != self.on_pc or rules.all() != self.rules.all()
        if changed:
            self.on_pc, self.rules = fresh, rules
            self._show()
        if changed or time.monotonic() - self.looked > RECHECK:
            self._compare(fresh=True)

    def _compare(self, fresh=False):
        """Find the folders that differ inside, in the background."""
        pick = self.backup()
        if not (pick and self.isVisible()):
            return
        if fresh:
            self.looked = time.monotonic()
            # Go on showing the last answer until there's a new one.
            self.differs = {k: v for k, v in self.differs.items() if k == pick["id"]}
        self.comparer.start(pick["id"], self.rules, fresh)
        self._explain(busy=True)

    def _compared(self, snapshot_id, folders):
        pick = self.backup()
        if not pick or pick["id"] != snapshot_id:
            return
        if folders is not None:
            self.differs[snapshot_id] = folders
            for pair in self.pairs:
                if pair.folder:
                    self._mark(pair)
        self._explain()

    def _explain(self, busy=False):
        def sign(status):
            return (f"<span style='background:{COLORS[status]};color:"
                    f"{'black' if status == CHANGED else 'white'}'><b>&nbsp;{SIGNS[status]}&nbsp;</b></span>")
        self.legend.setText(
            f"On this PC since the backup: &nbsp; {sign(ADDED)} added &nbsp;&nbsp; {sign(CHANGED)} modified &nbsp;&nbsp; "
            f"{sign(DELETED)} deleted"
            + (" &nbsp;&nbsp; <i>Comparing folders…</i>" if busy else ""))

    def close_down(self):
        self.comparer.close()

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
        self.rules = self.engine.rules()
        self.looked = -RECHECK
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
        self._compare(fresh=True)

    def _name_drive(self, row):
        r = row.data(0, Row.PATH)
        here = r["drive_id"] in self.connected
        row.setText(1, r["drive_name"])
        row.setToolTip(1, r["drive_name"] + ("" if here else " (not connected)"))
        row.setForeground(1, QBrush() if here else QColor(GREY))

    def _switch(self, *_):
        self._show()
        if self.backup() and self.backup()["id"] not in self.differs:
            self._compare()
        else:
            self.comparer.stop.set()    # it may be busy with another one
            self._explain()

    def _show(self):
        """Fill both trees, line by line: the chosen backup, and the PC now."""
        pick = self.backup()
        self.kept.clear()
        blocked = QSignalBlocker(self.now), QSignalBlocker(self.tree)
        scroll = self.tree.verticalScrollBar().value()
        self.now.clear()
        self.tree.clear()
        self.pairs = []
        if self.text:
            self._list_matches()
        else:
            tops = {p for p, *_ in self.engine.children(pick["id"])} if pick else set()
            tops = tops or {os.environ.get("SystemDrive", "C:") + "\\"}
            if False not in self.opened and pick:   # at first, open the drive if there's just one
                self.opened[False] = {t.lower() for t in tops} if len(tops) == 1 else set()
            for path in sorted(tops):
                self._line(None, path, True, look_like(path), (None, None) if pick else None, path)
        opened = self.opened.get(bool(self.text), ())
        for pair in self.pairs:         # grows as folders are filled
            path = pair.path.lower()
            if pair.folder and (path in opened or not self.text and any(
                    p != path and is_within(p, path) for p in self.wanted)):
                self._fill(pair)
            if path in opened:
                pair.now.setExpanded(True)
                pair.then.setExpanded(True)
            if path in self.wanted:
                self._select(pair)
        for b in blocked:
            b.unblock()
        self.tree.verticalScrollBar().setValue(scroll)
        self.now.verticalScrollBar().setValue(self.tree.verticalScrollBar().value())
        self._explain()
        self._update()

    @staticmethod
    def _select(pair):
        if pair.entry:
            pair.now.setSelected(True)
        if pair.kept:
            pair.then.setSelected(True)

    def _list_matches(self):
        if not self.backup():
            return
        hits = self.engine.search(self.text, self.backup()["id"], LIMIT)
        seen = set()
        for f in hits:
            # Offer matching folders on the way down, as well as the file.
            parts = f.path.split("\\")
            for i in range(1, len(parts)):
                path = "\\".join(parts[:i + 1])
                if self.text.lower() in parts[i].lower() and path.lower() not in seen:
                    seen.add(path.lower())
                    folder = i < len(parts) - 1
                    parent, name = ntpath.split(path)
                    there = self._look(parent)
                    entry = (there or {}).get(name.lower())
                    if entry and entry.folder != folder:
                        entry = None
                    self._line(None, path, folder, entry,
                               (None, None) if folder else (f.size, f.mtime), path, there is not None)
        if len(hits) == LIMIT:
            Row(self.now).setDisabled(True)
            Row(self.tree, [f"Only the first {LIMIT} matching files are shown"]).setDisabled(True)

    def _line(self, parent, path, folder, entry, kept, label=None, known=True):
        """Add a line to both trees, with a blank where there's nothing."""
        pair = Pair(path, folder, entry, kept, known)
        pair.now = Row(parent.now if parent else self.now)
        pair.then = Row(parent.then if parent else self.tree)
        for row, there in ((pair.now, entry), (pair.then, kept)):
            row.pair = pair
            if not there:       # it can't be chosen, but folders below still line up
                row.setFlags(Qt.ItemFlag.ItemIsEnabled)
                continue
            row.setData(0, Row.PATH, path)
            row.setText(NAME, label or (entry.name if row is pair.now else ntpath.basename(path)))
            if folder:
                row.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.ShowIndicator)
        if entry and not folder:
            pair.now.number(SIZE, entry.size)
            self._date(pair.now, datetime.fromtimestamp(entry.mtime))
        if kept and not folder:
            pair.then.number(SIZE, kept[0])
            self._date(pair.then, datetime.fromisoformat(kept[1]).astimezone())
        self.pairs.append(pair)
        self._mark(pair)
        return pair

    @staticmethod
    def _date(item, when):
        item.setText(MODIFIED, f"{when.day} {when:%b %Y}")
        item.setToolTip(MODIFIED, f"{when:%a} {when.day} {when:%b %Y %H:%M:%S}")

    def _status(self, pair):
        """How the two sides of a line differ, or None if they don't."""
        pick = self.backup()
        if not pick:
            return None
        inside = pair.folder and pair.path.lower() in self.differs.get(pick["id"], ())
        if pair.entry and pair.kept:
            changed = inside if pair.folder else not same_file(*pair.kept, pair.entry)
            return CHANGED if changed else None
        if pair.kept:
            return DELETED if pair.known else None
        # Only on the PC. That's no news for what was never meant to be backed up.
        if pair.folder:
            return ADDED if inside else APART
        return ADDED if self._included(pair.path, pair.entry) else APART

    def _included(self, path, entry):
        return not entry.skipped and self.rules.state(ntpath.dirname(path)) == INCLUDE

    def _mark(self, pair):
        status = self._status(pair)
        for row, there in ((pair.now, pair.entry), (pair.then, pair.kept)):
            if there:
                row.setIcon(NAME, self.icons[pair.folder, status])
                row.setToolTip(NAME, pair.path + (f"\n{WHY[status]}" if status else ""))
                for col in range(3):
                    row.setBackground(col, tint(status) if status in COLORS else QBrush())
                    row.setForeground(col, QColor(GREY) if status == APART else QBrush())

    def _look(self, folder):
        if folder not in self.on_pc:
            self.on_pc[folder] = look(folder)
        return self.on_pc[folder]

    def _fill(self, pair):
        """Add what is in a folder, on either side."""
        if pair.then.childCount() or not pair.folder:
            return
        there = self._look(pair.path) if pair.entry else {}
        kept = self.engine.children(self.backup()["id"], pair.path) if pair.kept else []
        lines = {}
        for path, folder, size, mtime in kept:
            lines[folder, ntpath.basename(path).lower()] = [path, None, (size, mtime)]
        for name, e in (there or {}).items():
            path = ntpath.join(pair.path, e.name)
            if (e.folder, name) in lines:
                lines[e.folder, name][1] = e
            elif not e.hidden and not (e.folder and e.skipped) or (
                    not e.folder and self._included(path, e)):
                lines[e.folder, name] = [path, e, None]
        for (folder, _), (path, entry, inside) in sorted(
                lines.items(), key=lambda i: (not i[0][0], i[0][1])):
            self._line(pair, path, folder, entry, inside, known=pair.known and there is not None)

    def _open(self, item):
        self._opened(item, True)

    def _close(self, item):
        self._opened(item, False)

    def _opened(self, item, on):
        """Remember it, and do the same in the other tree."""
        pair = item.pair
        opened = self.opened.setdefault(bool(self.text), set())
        (opened.add if on else opened.discard)(pair.path.lower())
        blocked = QSignalBlocker(self.now), QSignalBlocker(self.tree)
        if on:
            self._fill(pair)
        pair.now.setExpanded(on)
        pair.then.setExpanded(on)
        for b in blocked:
            b.unblock()

    def _picked(self):
        self._choose(self.tree)

    def _picked_now(self):
        self._choose(self.now)

    def _choose(self, tree):
        """What was clicked in one tree is chosen in the other as well."""
        pairs = [i.pair for i in tree.selectedItems()]
        self.wanted = {p.path.lower() for p in pairs}
        other = self.now if tree is self.tree else self.tree
        blocked = QSignalBlocker(other)
        other.clearSelection()
        for pair in pairs:
            self._select(pair)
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

    def ask_replace(self, replaced, folder):
        """Show what will be replaced, and where it is saved first."""
        return ReplaceDialog(replaced, folder, self).exec() == ReplaceDialog.DialogCode.Accepted

    def restore(self):
        paths = self.chosen()
        snapshot = self.backup()["id"]
        stamp = f"{datetime.now():%Y-%m-%d %H.%M.%S}"
        if self.to_folder.isChecked():
            base = self.where.text().strip()
            if not ntpath.isabs(base) or not ntpath.splitdrive(base)[0]:
                QMessageBox.warning(self, "Restore", "Choose a full folder path to restore into.")
                return
            self._start(snapshot, paths, ntpath.join(base, stamp))
            return
        save_to = str(self.home / f"Replaced {stamp}")

        def planned(plan):
            if not plan.replaced or self.ask_replace(plan.replaced, save_to):
                self._start(snapshot, paths, None, save_to=save_to, plan=plan)

        def failed(exc):
            if isinstance(exc, Stopped):
                return
            if not isinstance(exc, (EngineError, DriveError, ResticError, OSError)):
                raise exc
            QMessageBox.warning(self, "Restore", f"Nothing was restored. {exc}")
        self.jobs.run("Checking what would be replaced",
                      lambda progress, cancel: self.engine.plan_restore(snapshot, paths, cancel),
                      planned, failed)

    def _start(self, snapshot, paths, target, **how):
        def work(progress, cancel):
            return self.engine.restore(snapshot, paths, target, progress=progress, cancel=cancel, **how)

        def then(out):
            out.place = target or ntpath.dirname(paths[0])
            self.finished.emit(out)
        what = ntpath.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} items"
        self.jobs.run(f"Restoring {what}", work, then)
