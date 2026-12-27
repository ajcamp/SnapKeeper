"""Shared bits: formatting, and doing slow work off the window's thread."""
import ctypes
import threading
import time
from collections import OrderedDict
from datetime import datetime

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QTreeWidgetItem

from ..paths import is_within, key

GREEN, YELLOW, RED, GREY = "#2e9e4f", "#e0a100", "#d13438", "#8a8a8a"


def size_text(n):
    if n is None:
        return ""
    n = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


def time_left(seconds):
    minutes = int(seconds) // 60 + 1
    if minutes < 60:
        return f"about {minutes} min left"
    hours = round(minutes / 60)
    return f"about {hours} hour{'s' if hours > 1 else ''} left"


def progress_text(msg):
    """(text, warning) for a progress report from a backup or restore."""
    done, total = msg.get("percent_done", 0), msg.get("total_bytes")
    drive = msg.get("drive")
    parts = [f"{'Backing up to ' + drive if drive else 'Restoring'}: {done:.0%} done"]
    moved = msg.get("bytes_done", msg.get("bytes_restored")) or 0
    if total:
        parts.append(f"{size_text(moved)} of the {size_text(total)} in the chosen folders "
                     "processed" if drive else f"{size_text(moved)} of {size_text(total)} restored")
    if msg.get("seconds_remaining"):
        parts.append(time_left(msg["seconds_remaining"]))
    room, warning = msg.get("room"), ""
    if room is not None:
        parts.append(f"{size_text(room)} of room left on the drive")
        # Later backups skip unchanged files, so this only holds for a first one.
        if msg.get("first") and total and total - moved > room:
            warning = (f"This probably won't fit: {size_text(total - moved)} still to go. "
                       "Cancel, then choose fewer folders on the Drives tab.")
    return "  ·  ".join(parts), warning


def date_text(iso):
    if not iso:
        return ""
    when = datetime.fromisoformat(iso).astimezone()
    days = (datetime.now().astimezone().date() - when.date()).days
    day = {0: "Today", 1: "Yesterday"}.get(days) or f"{when:%a} {when.day} {when:%b %Y}"
    return f"{day} {when:%H:%M}"


def dot(color):
    pix = QPixmap(QSize(32, 32))
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(6, 6, 20, 20)
    p.end()
    return QIcon(pix)


class Row(QTreeWidgetItem):
    """A tree row that sorts numbers by value: put them in SORT."""
    SORT = Qt.ItemDataRole.UserRole + 1
    PATH = Qt.ItemDataRole.UserRole

    def __lt__(self, other):
        col = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.data(col, self.SORT), other.data(col, self.SORT)
        if a is not None or b is not None:
            return (a or 0) < (b or 0)
        return self.text(col).lower() < other.text(col).lower()

    def number(self, col, value, text=None):
        self.setData(col, self.SORT, value)
        self.setText(col, size_text(value) if text is None else text)
        self.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    @property
    def path(self):
        return self.data(0, self.PATH)


class Jobs(QObject):
    """Runs one slow job at a time on another thread. Signals arrive on the
    window's thread."""
    started = Signal(str)
    progress = Signal(object)
    ended = Signal()
    _done = Signal(object, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancel = threading.Event()
        self.thread = None
        self._done.connect(self._finish)

    @property
    def busy(self):
        return self.thread is not None

    def run(self, label, work, then=None, failed=None):
        """work(progress, cancel) runs elsewhere; then(result) or
        failed(exception) runs back here."""
        if self.busy:
            return False
        self.cancel.clear()
        last = [0.0]

        def progress(msg):
            if time.monotonic() - last[0] > 0.2:
                last[0] = time.monotonic()
                self.progress.emit(msg)

        def body():
            # Don't let the PC go to sleep in the middle.
            CONTINUOUS, SYSTEM_REQUIRED = 0x80000000, 1
            awake = ctypes.windll.kernel32.SetThreadExecutionState
            awake(CONTINUOUS | SYSTEM_REQUIRED)
            try:
                result, error = work(progress, self.cancel), None
            except Exception as exc:
                result, error = None, exc
            finally:
                awake(CONTINUOUS)
            self._done.emit((then, failed), result, error)

        self.thread = threading.Thread(target=body)
        self.started.emit(label)
        self.thread.start()
        return True

    def _finish(self, handlers, result, error):
        self.thread.join()
        self.thread = None
        self.ended.emit()
        then, failed = handlers
        if error is not None:
            if failed is None:
                raise error
            failed(error)
        elif then:
            then(result)


class Sizes(QObject):
    """Measures folders in the background and remembers the answers."""
    measured = Signal(str)

    def __init__(self, get_rules, parent=None):
        super().__init__(parent)
        self._get_rules = get_rules
        self._known, self._queue = {}, OrderedDict()
        self._wake = threading.Condition()
        self._closing = False
        self._paused = True         # until the window is showing
        self._generation = 0
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def get(self, path):
        """The size if known; otherwise None, and measured fires later."""
        with self._wake:
            if key(path) in self._known:
                return self._known[key(path)]
            self._queue[key(path)] = path
            self._wake.notify()
        return None

    def forget(self, path=None):
        """Something changed at path (or anywhere)."""
        with self._wake:
            self._generation += 1
            for k in list(self._known):
                if path is None or is_within(k, path) or is_within(path, k):
                    del self._known[k]

    def pause(self, paused):
        with self._wake:
            self._paused = paused
            self._wake.notify()

    def close(self):
        with self._wake:
            self._closing = True
            self._wake.notify()
        self._thread.join(10)

    def _work(self):
        while True:
            with self._wake:
                while (self._paused or not self._queue) and not self._closing:
                    self._wake.wait()
                if self._closing:
                    return
                k, path = self._queue.popitem(last=False)
                generation = self._generation
            size = self._get_rules().measure(
                path, lambda: self._closing or generation != self._generation)
            with self._wake:
                if self._closing:
                    return
                if size is None or generation != self._generation:
                    self._queue[k] = path       # rules changed meanwhile
                    continue
                self._known[k] = size
            self.measured.emit(path)
