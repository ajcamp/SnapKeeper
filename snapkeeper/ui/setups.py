"""Setups tab: save the current choices under a name, and bring them back."""
import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .. import setups
from ..engine import EngineError
from ..rules import EXCLUDE, INCLUDE, UNDECIDED
from .common import GREEN, GREY, date_text, dot

NAME = Qt.ItemDataRole.UserRole
MANY = 12           # paths listed in the question before "and n more"


def some(paths, limit=MANY):
    paths = sorted(paths, key=str.lower)
    more = len(paths) - limit
    return ", ".join(paths[:limit]) + (f" and {more} more" if more > 0 else "")


def _daily(schedule):
    return f"every day at {schedule[1]}" if schedule[0] == "on" else "only when you ask"


class SetupsTab(QWidget):
    changed = Signal()

    def __init__(self, engine, sizes):
        super().__init__()
        self.engine, self.sizes = engine, sizes
        self.icons = {True: dot(GREEN), False: dot(GREY)}
        note = QLabel("A setup is your folder decisions, what goes on each drive, and the daily "
                      "schedule. Using one never touches your files or any backups.")
        note.setWordWrap(True)
        self.list = QListWidget()
        self.list.setMaximumWidth(320)
        self.list.currentItemChanged.connect(self._show)
        self.about = QLabel()
        self.about.setWordWrap(True)
        self.about.setAlignment(Qt.AlignmentFlag.AlignTop)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(self.about)
        self.save = QPushButton("Save current setup…")
        self.use = QPushButton("Use this setup…")
        self.delete = QPushButton("Delete…")
        self.save.clicked.connect(self._save)
        self.use.clicked.connect(self._use)
        self.delete.clicked.connect(self._delete)
        buttons = QHBoxLayout()
        for b in (self.save, self.use, self.delete):
            buttons.addWidget(b)
        buttons.addStretch(1)
        middle = QHBoxLayout()
        middle.addWidget(self.list)
        middle.addWidget(area, 1)
        box = QVBoxLayout(self)
        box.addWidget(note)
        box.addLayout(middle, 1)
        box.addLayout(buttons)
        self.refresh()

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)

    def current(self):
        item = self.list.currentItem()
        return item.data(NAME) if item else None

    def refresh(self, pick=None):
        keep = pick or self.current()
        self.list.blockSignals(True)
        self.list.clear()
        for name in setups.names(self.engine):
            same = not setups.changes(self.engine, name)
            item = QListWidgetItem(self.icons[same], name + ("  (in use)" if same else ""), self.list)
            item.setData(NAME, name)
            if name == keep:
                self.list.setCurrentItem(item)
        if not self.list.currentItem() and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self._show()

    def _show(self, *_):
        name = self.current()
        self.delete.setEnabled(name is not None)
        self.use.setEnabled(name is not None and bool(setups.changes(self.engine, name)))
        if name is None:
            self.about.setText("Nothing saved yet. Get everything the way you like it, then "
                               "choose “Save current setup…”.")
            return
        s = setups.load(self.engine, name)
        e = html.escape
        included = [p for p, state in s["rules"].items() if state == INCLUDE]
        lines = [f"<h3>{e(name)}</h3>", f"Saved {date_text(s['saved'])}",
                 f"<b>Backs up:</b> {_daily(s['schedule'])}",
                 f"<b>Included ({len(included)}):</b> {e(some(included, 200)) or 'nothing'}",
                 f"<b>Excluded:</b> {sum(v == EXCLUDE for v in s['rules'].values())} folders"]
        for d in s["drives"]:
            what = ("everything that is included" if d["folders"] is None
                    else some(d["folders"], 200) or "nothing")
            lines.append(f"<b>{e(d['name'])}:</b> {e(what)}")
        self.about.setText("<br><br>".join(lines))

    def _save(self):
        name, ok = QInputDialog.getText(self, "Save current setup", "Name for this setup:")
        name = name.strip()
        if not ok or not name:
            return
        old = setups.existing(self.engine, name)
        if old and old != setups.PREVIOUS and not self._sure(
                "Replace this setup?", f"There is already a setup called {old}. Replace it with "
                "your current choices?"):
            return
        try:
            self.refresh(setups.save(self.engine, name))
        except EngineError as exc:
            QMessageBox.warning(self, "SnapKeeper", str(exc))

    def question(self, name):
        """What using this setup would do, in words."""
        c = setups.changes(self.engine, name)
        parts = []
        for state, words in ((INCLUDE, "Will be included"), (EXCLUDE, "Will be excluded"),
                             (UNDECIDED, "Will need a decision again (not in this setup)")):
            paths = [p for p, s in c.rules.items() if s == state]
            if paths:
                parts.append(f"{words}: {some(paths)}")
        for drive, folders in c.drives:
            parts.append(f"{drive['name']} will get: " + (
                "everything that is included" if folders is None else some(folders) or "nothing"))
        if c.schedule:
            parts.append(f"Will back up {_daily(c.schedule)}")
        if c.missing:
            parts.append("Not on your list of drives now, so skipped: " + some(c.missing))
        if c.others:
            parts.append("Not part of this setup, so left as it is: " + some(c.others))
        return "\n\n".join(parts + [f"Your present choices will be saved as “{setups.PREVIOUS}”."])

    def _use(self):
        name = self.current()
        if not self._sure(f"Use {name}?", self.question(name)):
            return
        done = setups.use(self.engine, name)
        for path in done.rules:
            self.sizes.forget(path)
        self.refresh(name)
        self.changed.emit()

    def _delete(self):
        name = self.current()
        if self._sure("Delete this setup?", f"Delete the saved setup {name}? Your present "
                      "choices and your backups aren't affected."):
            setups.delete(self.engine, name)
            self.refresh()

    def _sure(self, title, text):
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        return QMessageBox.question(self, title, text, yes | no, no) == yes
