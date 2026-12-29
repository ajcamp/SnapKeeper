"""Folders tab: decide what gets backed up, and see how big it is."""
import os
from datetime import datetime

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QMessageBox, QPushButton, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QTreeWidget, QVBoxLayout, QWidget)

from .. import review
from ..paths import is_within, key, norm
from ..rules import EXCLUDE, INCLUDE, UNDECIDED
from .common import RED, Row, date_text, size_text

NAME, SIZE, LAST, BACKED, ADDED, STORED = range(6)
HEADERS = ["Folder", "Size now", "Last backup", "In last backup",
           "Added last time", "Used on drives"]
TIPS = {SIZE: "What a backup would cover today, without excluded folders or online-only files",
        BACKED: "Size of this folder in its newest backup",
        ADDED: "Space the newest backup of this folder took on the drive",
        STORED: "Space taken by every backed-up version of this folder, on all drives"}


class BoxDelegate(QStyledItemDelegate):
    """Shows a partly included folder with a grey tick, and an undecided one
    with a red empty box."""
    NEEDS_DECISION = Qt.ItemDataRole.UserRole + 2

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if not index.data(self.NEEDS_DECISION):
            return
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        box = option.widget.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, option.widget)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(RED), 2))
        painter.setBrush(QColor(209, 52, 56, 45))
        painter.drawRoundedRect(QRectF(box).adjusted(1, 1, -1, -1), 3, 3)
        painter.restore()

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if option.checkState == Qt.CheckState.PartiallyChecked:
            option.checkState = Qt.CheckState.Checked
            option.palette.setColor(QPalette.ColorRole.Accent, QColor("#a6a6a6"))


class FoldersTab(QWidget):
    changed = Signal()

    def __init__(self, engine, sizes, jobs, home=None):
        super().__init__()
        self.engine, self.sizes, self.jobs, self.home = engine, sizes, jobs, home
        self.items, self.opened, self.listing = {}, None, False

        self.banner = QLabel()
        self.only = QCheckBox("Show only undecided")
        self.only.toggled.connect(self.refresh)
        top = QHBoxLayout()
        top.addWidget(self.banner, 1)
        top.addWidget(self.only)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(HEADERS)
        self.tree.setItemDelegateForColumn(NAME, BoxDelegate(self.tree))
        self.tree.headerItem().setToolTip(NAME, "Ticked: backed up\nGrey tick: partly backed up\n"
                                                "Empty: not backed up\nRed: undecided, so not "
                                                "backed up yet")
        for col, tip in TIPS.items():
            self.tree.headerItem().setToolTip(col, tip)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        for col, width in ((SIZE, 90), (LAST, 180), (BACKED, 105),
                           (ADDED, 115), (STORED, 110)):
            self.tree.setColumnWidth(col, width)
        # Sorted only when asked, so rows don't move while sizes are filled in.
        self.order = None           # (column, direction), or None for the usual order
        header = self.tree.header()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.setToolTip("Click to sort, again to reverse, and once more for the usual order")
        header.sectionClicked.connect(self._sort_by)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.itemSelectionChanged.connect(self._selection)
        self.tree.itemChanged.connect(self._ticked)

        self.include = QPushButton("Include")
        self.exclude = QPushButton("Exclude")
        self.clear = QPushButton("Clear decision")
        self.add = QPushButton("Include a folder elsewhere…")
        self.include.clicked.connect(lambda: self.decide(INCLUDE))
        self.exclude.clicked.connect(lambda: self.decide(EXCLUDE))
        self.clear.clicked.connect(lambda: self.decide(UNDECIDED))
        self.add.clicked.connect(self._add)
        bottom = QHBoxLayout()
        for b in (self.include, self.exclude, self.clear):
            bottom.addWidget(b)
        bottom.addStretch(1)
        self.review = QPushButton("List what isn't backed up…")
        self.review.setToolTip("Makes a text file of names and places, for you or Claude to look "
                               "through. It stays on this PC.")
        self.review.clicked.connect(self._review)
        bottom.addWidget(self.review)
        bottom.addWidget(self.add)

        box = QVBoxLayout(self)
        box.addLayout(top)
        box.addWidget(self.tree, 1)
        box.addLayout(bottom)
        sizes.measured.connect(self._measured)
        self.refresh()

    def refresh(self):
        """Re-read everything, keeping open folders and the selection."""
        first = self.opened is None
        if first or not self.listing:   # what was open in the full tree
            self.opened = [p for p, i in self.items.items() if i.isExpanded()]
        self.listing = self.only.isChecked()
        picked = {key(i.path) for i in self.tree.selectedItems()}
        scroll = self.tree.verticalScrollBar().value()
        self.rules = self.engine.rules()
        self.watched = [r["path"] for r in self.engine.db.all("SELECT path FROM watched ORDER BY path")]
        undecided = self.undecided = self.engine.undecided()
        self.items = {}
        self.tree.blockSignals(True)
        self.tree.clear()
        if self.only.isChecked():
            for path in undecided:
                self._row(self.tree, path, path)
        else:
            for path in self.watched:
                item = self._row(self.tree, path, path)
                if first:
                    self._fill(item)
                    item.setExpanded(True)
            for path in self.rules.roots():
                if not any(is_within(path, w) for w in self.watched):
                    self._row(self.tree, path, path)
        for k in sorted(self.opened, key=len):
            if k in self.items:
                self._fill(self.items[k])
                self.items[k].setExpanded(True)
        self._sort()
        for k in picked:
            if k in self.items:
                self.items[k].setSelected(True)
        self.tree.blockSignals(False)
        self.tree.verticalScrollBar().setValue(scroll)
        n = len(undecided)
        self.banner.setText(
            f"<b>{n} folder{'s need' if n != 1 else ' needs'} a decision.</b> "
            "Undecided folders have a red box, and are not backed up." if n else "Every folder has been decided.")
        self._selection()

    def _row(self, parent, path, label):
        blocked = QSignalBlocker(self.tree)     # only the user's ticks count
        item = Row(parent)
        item.setData(0, Row.PATH, path)
        item.setText(NAME, label)
        item.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.ShowIndicator)
        self.items[key(path)] = item
        self._describe(item)
        blocked.unblock()
        return item

    def _describe(self, item):
        path, state = item.path, self.rules.state(item.path)
        text = {INCLUDE: "Included", EXCLUDE: "Excluded", UNDECIDED: "Undecided"}[state]
        inside = self.rules.has_rules_below(path) or any(
            key(w) != key(path) and is_within(w, path) for w in self.watched)
        container = False
        if state == UNDECIDED and (inside or any(key(w) == key(path) for w in self.watched)):
            text, container = "Decided inside", True
        elif state == INCLUDE and self.rules.has_rules_below(path, EXCLUDE):
            text = "Included, with exceptions"
        elif state == EXCLUDE and self.rules.has_rules_below(path, INCLUDE):
            text = "Excluded, with exceptions"
        elif self.rules.own(path) is None and state != UNDECIDED:
            text += " (from above)"
        item.setToolTip(NAME, f"{path}\n{text}")
        item.setCheckState(NAME, self._box(path, state))
        item.setData(NAME, BoxDelegate.NEEDS_DECISION, state == UNDECIDED and not container)
        if not container and state != EXCLUDE:
            self._show_size(item)
        stats = self.engine.folder_stats(path)
        if stats:
            item.setText(LAST, date_text(stats["time"]))
            item.setData(LAST, Row.SORT, datetime.fromisoformat(stats["time"]).timestamp())
            item.setToolTip(LAST, "On " + stats["drive_name"])
            item.number(BACKED, stats["bytes"])
            item.number(ADDED, stats["added"])
            item.number(STORED, stats["stored"])

    def _box(self, path, state):
        if self.rules.has_rules_below(path, EXCLUDE if state == INCLUDE else INCLUDE):
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Checked if state == INCLUDE else Qt.CheckState.Unchecked

    def _show_size(self, item):
        size = self.sizes.get(item.path)
        item.number(SIZE, size, "measuring…" if size is None else size_text(size))

    def _measured(self, path):
        item = self.items.get(key(path))
        if item:
            self._show_size(item)

    def _sort_by(self, col):
        """First click sorts, the second reverses, the third is back to usual."""
        up, down = Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder
        # Biggest and newest first; names from the top.
        turns = [up, down] if col == NAME else [down, up]
        if not self.order or self.order[0] != col:
            self.order = col, turns[0]
        elif self.order[1] == turns[0]:
            self.order = col, turns[1]
        else:
            self.order = None
        self.refresh()

    def _sort(self):
        if self.order:
            self.tree.sortItems(*self.order)
        else:
            self.tree.header().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)

    def _expand(self, item):
        self._fill(item)

    def look_again(self):
        """Show folders that were made, renamed or deleted since the last look.
        Leaves the tree alone if there are none, so a click isn't lost."""
        empty = Row.ChildIndicatorPolicy.DontShowIndicator
        stale = [i.path for i in self.items.values()
                 if (i.childCount() or i.childIndicatorPolicy() == empty)
                 and {key(p) for p in self._subfolders(i.path)}
                 != {key(i.child(n).path) for n in range(i.childCount())}]
        if stale or self.engine.undecided() != self.undecided:
            for path in stale:
                self.sizes.forget(path)
            self.refresh()
            self.changed.emit()

    @staticmethod
    def _subfolders(path):
        found = []
        try:
            with os.scandir(path) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False) and not e.is_junction():
                            found.append(norm(e.path))
                    except OSError:
                        continue
        except OSError:
            pass
        return found

    def _fill(self, item):
        if item.childCount():
            return
        found = self._subfolders(item.path)
        # Undecided first, so they can't be missed.
        for path in sorted(found, key=lambda p: (self.rules.state(p) != UNDECIDED
                                                 or self.rules.has_rules_below(p), p.lower())):
            self._row(item, path, os.path.basename(path))
        if self.order:
            item.sortChildren(*self.order)
        if not found:
            item.setChildIndicatorPolicy(Row.ChildIndicatorPolicy.DontShowIndicator)

    def _selection(self):
        some = bool(self.tree.selectedItems())
        self.include.setEnabled(some)
        self.exclude.setEnabled(some)
        self.clear.setEnabled(any(self.rules.own(i.path) for i in self.tree.selectedItems()))

    def decide(self, state):
        paths = [i.path for i in self.tree.selectedItems()]
        for path in paths:
            self.engine.set_rule(path, state)
        for path in paths:
            self.sizes.forget(path)
        self.refresh()
        self.changed.emit()

    def _ticked(self, item, col):
        if col == NAME:
            path, on = item.path, item.checkState(NAME) == Qt.CheckState.Checked
            # Not now: this rebuilds the tree, which is still busy with the click.
            QTimer.singleShot(0, self, lambda: self.tick(path, on))

    def tick(self, path, on):
        """The box was clicked: include or exclude the folder and all that's in it."""
        if on and self.rules.has_rules_below(path) and QMessageBox.question(
                self, "SnapKeeper", f"Back up everything in {path}?\n\nThis replaces the decisions "
                "already made about folders inside it, including any that are excluded.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            self.refresh()          # put the box back
            return
        self.engine.set_rule_throughout(path, INCLUDE if on else EXCLUDE)
        self.sizes.forget(path)
        self.refresh()
        self.changed.emit()

    def _add(self):
        path = QFileDialog.getExistingDirectory(self, "Include a folder")
        if path:
            self.engine.set_rule(path, INCLUDE)
            self.sizes.forget(path)
            self.refresh()
            self.changed.emit()

    # ---- the list of files that aren't backed up -----------------------------

    def _review(self):
        since = self.engine.setting("reviewed")
        if since:
            box = QMessageBox(QMessageBox.Icon.Question, "List what isn't backed up",
                              "Which files?", parent=self)
            new = box.addButton(f"Only new since {date_text(datetime.fromtimestamp(float(since)).astimezone().isoformat())}",
                                QMessageBox.ButtonRole.AcceptRole)
            every = box.addButton("All of them", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() not in (new, every):
                return
            since = float(since) if box.clickedButton() is new else None
        self.make_review(since)

    def make_review(self, since=None):
        def failed(exc):
            if not isinstance(exc, OSError):
                raise exc
            QMessageBox.warning(self, "SnapKeeper", f"Couldn't make the list: {exc}")
        self.jobs.run("Listing what isn't backed up",
                      lambda progress, cancel: review.write(self.engine, since, self.home,
                                                            cancel.is_set),
                      lambda made: made and self.offer_review(*made), failed)

    def offer_review(self, path, files, folders):
        box = QMessageBox(QMessageBox.Icon.Information, "List what isn't backed up",
                          f"{files:,} file{'' if files == 1 else 's'} in {folders:,} "
                          f"folder{'' if folders == 1 else 's'} aren't backed up.\n\n{path}\n\n"
                          "The list has names, sizes and dates, nothing from inside the files. To "
                          "have Claude look through it, copy its location and paste it in the chat.",
                          parent=self)
        show = box.addButton("Open the list", QMessageBox.ButtonRole.ActionRole)
        copy = box.addButton("Copy its location", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is show:
            os.startfile(path)
        elif box.clickedButton() is copy:
            QApplication.clipboard().setText(str(path))
