"""Asks before a restore replaces anything, showing exactly what."""
import html
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHeaderView, QLabel, QTreeWidget,
                               QVBoxLayout)

from ..replace import FILE, LINK
from .common import RED, Row, date_text, size_text

SHOWN = 1000


def described(size, iso):
    return f"{date_text(iso)}, {size_text(size)}"


def note(r):
    if r.kind == LINK:
        return "A link. What it points to is kept"
    if r.old_mtime is None:
        return "In the way of a folder"
    return ("Yours is newer" if r.newer else "") + (
        (", and in no backup" if r.newer else "In no backup") if r.unsaved else "")


class ReplaceDialog(QDialog):
    def __init__(self, replaced, folder, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Replace what is there now?")
        self.resize(980, 460)
        n = len(replaced)
        newer = sum(r.newer for r in replaced)
        unsaved = sum(r.unsaved for r in replaced)
        text = (f"<b>{n:,} file{' on this PC' if n == 1 else 's on this PC'} will be replaced</b> "
                "by what's in the backup. Files that aren't in the backup are kept.")
        if newer:
            text += (f"<br><b style='color:{RED}'>{newer:,} of yours {'is' if newer == 1 else 'are'} "
                     "newer than the backup.</b>")
        if unsaved:
            text += (f" <b style='color:{RED}'>{unsaved:,} {'is' if unsaved == 1 else 'are'} "
                     "in no backup at all.</b>")
        top = QLabel(text)
        top.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Will be replaced", "On this PC now", "In the backup", "Note"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 205), (2, 205), (3, 210)):
            self.tree.setColumnWidth(col, width)
        # The ones with most to lose come first.
        for r in sorted(replaced, key=lambda r: (not r.unsaved, not r.newer, r.path.lower()))[:SHOWN]:
            now = datetime.fromtimestamp(r.mtime).astimezone().isoformat()
            row = Row(self.tree, [r.path, described(r.size, now) if r.kind == FILE else "",
                                  described(r.old_size, r.old_mtime) if r.old_mtime else "", note(r)])
            row.setToolTip(0, r.path)
            if r.newer or r.unsaved:
                row.setForeground(3, QColor(RED))
        if n > SHOWN:
            Row(self.tree, [f"and {n - SHOWN:,} more"])
        bottom = QLabel(f"What's there now will first be copied to<br><b>{html.escape(folder)}</b><br>"
                        "If that can't be done, nothing is replaced.")
        bottom.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Save them, then replace")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setAutoDefault(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        for part in (top, self.tree, bottom, buttons):
            box.addWidget(part)
