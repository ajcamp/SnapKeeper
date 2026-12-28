"""What to do about a full drive: remove its oldest snapshots, or retire it."""
import html

from PySide6.QtWidgets import (QButtonGroup, QDialog, QDialogButtonBox, QLabel, QRadioButton,
                               QVBoxLayout)

from .common import date_text, size_text

RETIRE = "retire"


class MakeRoom(QDialog):
    def __init__(self, name, ways, parent=None):
        """ways: [(snapshots, bytes freed, files with no other backup)]"""
        super().__init__(parent)
        self.setWindowTitle(f"Make room on {name}")
        self.setMinimumWidth(560)
        box = QVBoxLayout(self)
        intro = QLabel("Your own files on this PC are never touched. What would you like to do?")
        intro.setWordWrap(True)
        box.addWidget(intro)
        self.group, self.choices = QButtonGroup(self), []
        for snaps, freed, lost in ways:
            if not snaps:
                text = "Only clean up leftovers from unfinished backups"
                note = "No snapshots are removed."
            else:
                n = len(snaps)
                text = (f"Remove the oldest snapshot, from {date_text(snaps[0]['time'])}" if n == 1
                        else f"Remove the {n} oldest snapshots, up to {date_text(snaps[-1]['time'])}")
                note = "Everything in them also has a newer or another backup."
                if lost:
                    names = ", ".join(lost[:3]) + (f" and {len(lost) - 3:,} more" if len(lost) > 3 else "")
                    note = (f"<b>{len(lost):,} file{'s have' if len(lost) > 1 else ' has'} no other "
                            f"backup</b> and couldn't be restored any more: {html.escape(names)}")
                else:
                    note += " Older versions of changed files are lost."
            self._add(f"{text}. Frees about {size_text(freed)}", note, [s["id"] for s in snaps])
        if not ways:
            box_note = QLabel("There is nothing on this drive that can be removed: only its newest "
                              "backup is left. Choose fewer folders for it, or use a bigger drive.")
            box_note.setWordWrap(True)
            box.addWidget(box_note)
        self._add(f"Retire {name}: keep it exactly as it is, for good",
                  "It is never written to again, but you can still restore from it. Its folders "
                  "then need another drive. This can't be undone.", RETIRE)
        for button, note in self._rows:
            box.addWidget(button)
            box.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Do this")
        self.ok.setEnabled(False)       # nothing is chosen for you
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Decide later")
        self.group.buttonClicked.connect(lambda _: self.ok.setEnabled(True))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    _rows = ()

    def _add(self, text, note, value):
        button, label = QRadioButton(text), QLabel(note)
        label.setWordWrap(True)
        label.setIndent(24)
        self.group.addButton(button, len(self.choices))
        self.choices.append(value)
        self._rows = [*self._rows, (button, label)]

    def choice(self):
        """RETIRE, or the ids of the snapshots to remove."""
        return self.choices[self.group.checkedId()]
