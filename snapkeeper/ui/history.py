"""History tab: what ran, how it went, and exactly what went wrong."""
from PySide6.QtWidgets import (QHeaderView, QLabel, QSplitter, QTreeWidget, QVBoxLayout, QWidget)
from PySide6.QtCore import Qt

from .common import GREEN, GREY, RED, YELLOW, Row, date_text, dot

KINDS = {"backup": "Backup", "restore": "Restore", "verify": "Verification",
         "test_restore": "Test restore", "cleanup": "Making room"}
STATUS = {"ok": ("OK", GREEN), "incomplete": ("Some problems", RED), "failed": ("Failed", RED),
          "drive_full": ("Drive full", RED), "drive_missing": ("Drive not connected", YELLOW),
          "cancelled": ("Cancelled", GREY), "interrupted": ("Interrupted", YELLOW),
          "running": ("Running", GREY)}


class HistoryTab(QWidget):
    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.icons = {c: dot(c) for c in (GREEN, GREY, RED, YELLOW)}
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["When", "What", "Drive", "Result", "Details"])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        for col, width in enumerate((190, 110, 130, 160)):
            self.list.setColumnWidth(col, width)
        self.list.currentItemChanged.connect(self._show)
        self.label = QLabel()
        self.problems = QTreeWidget()
        self.problems.setHeaderLabels(["File or folder", "Problem"])
        self.problems.setRootIsDecorated(False)
        self.problems.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.problems.setColumnWidth(1, 420)
        lower = QWidget()
        box = QVBoxLayout(lower)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.label)
        box.addWidget(self.problems)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.list)
        split.addWidget(lower)
        split.setSizes([400, 200])
        QVBoxLayout(self).addWidget(split)
        self.refresh()

    def refresh(self):
        item = self.list.currentItem()
        # Follow the newest run, unless an older one is being looked at.
        keep = item.path if item and self.list.indexOfTopLevelItem(item) > 0 else None
        self.list.clear()
        for r in self.engine.runs():
            text, color = STATUS.get(r["status"], (r["status"], GREY))
            row = Row(self.list, [date_text(r["started"]), KINDS.get(r["kind"], r["kind"]),
                                  r["drive_name"] or "", text, r["message"].split("\n")[0]])
            row.setToolTip(4, r["message"])
            row.setIcon(3, self.icons[color])
            row.setData(0, Row.PATH, r["id"])
        if self.list.topLevelItemCount():
            rows = [self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount())]
            self.list.setCurrentItem(next((r for r in rows if r.path == keep), rows[0]))
        self._show()

    def _show(self, *_):
        self.problems.clear()
        item = self.list.currentItem()
        found = self.engine.run_problems(item.path) if item else []
        self.label.setText(f"{len(found)} problem{'' if len(found) == 1 else 's'} in this run"
                           if found else "No problems with individual files in this run.")
        for p in found:
            row = Row(self.problems, [p["item"], p["message"]])
            row.setToolTip(0, p["item"])
            row.setToolTip(1, p["message"])
