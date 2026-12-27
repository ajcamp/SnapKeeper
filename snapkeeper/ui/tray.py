"""The tray icon: health at a glance, and a message when something changes."""
import json
from datetime import timedelta

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..health import BAD, GOOD, WARN, now, when
from .common import GREEN, RED, YELLOW

BLUE = "#2f7fd6"
REMIND = timedelta(days=1)
SHOW_SUCCESS = 60_000       # how long green shows after a good backup, in ms
# A shape as well as a color, so it doesn't rely on telling red from green.
MARKS = {
    "good": (GREEN, [[(9, 17), (14, 22), (23, 11)]]),
    "busy": (BLUE, [[(16, 23), (16, 9)], [(10, 15), (16, 9), (22, 15)]]),
    "warn": (YELLOW, [[(16, 8), (16, 18)], [(16, 23), (16, 23.5)]]),
    "bad": (RED, [[(11, 11), (21, 21)], [(21, 11), (11, 21)]]),
}


def status_icon(kind):
    color, lines = MARKS[kind]
    pix = QPixmap(QSize(64, 64))
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(1, 1, 30, 30)
    p.setPen(QPen(QColor("white"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for line in lines:
        p.drawPolyline([QPointF(*pt) for pt in line])
    p.end()
    return QIcon(pix)


def tokens(issue):
    """An issue's key, split so that one folder joining a list of them counts
    as news, but one leaving it doesn't."""
    kind, _, rest = issue.key.partition(":")
    return {f"{kind}:{part}" for part in rest.split("|")}


class Tray(QObject):
    def __init__(self, engine, window):
        super().__init__(window)
        self.engine, self.window = engine, window
        self.icons = {k: status_icon(k) for k in MARKS}
        self.kind = None
        self.icon = QSystemTrayIcon(self)
        self.menu = QMenu()
        self.summary = QAction("", self.menu, enabled=False)
        self.open = QAction("Open SnapKeeper", self.menu)
        self.go = QAction("Back up now", self.menu)
        self.stop = QAction("Cancel", self.menu)
        self.quit = QAction("Quit", self.menu)
        self.menu.addAction(self.summary)
        self.menu.addSeparator()
        for a in (self.open, self.go, self.stop):
            self.menu.addAction(a)
        self.menu.addSeparator()
        self.menu.addAction(self.quit)
        self.menu.setDefaultAction(self.open)
        self.icon.setContextMenu(self.menu)
        self.open.triggered.connect(window.bring_up)
        self.go.triggered.connect(window.backup_from_tray)
        self.stop.triggered.connect(window.cancel)
        self.quit.triggered.connect(window.quit)
        self.icon.activated.connect(self._clicked)
        self.icon.messageClicked.connect(self._message_clicked)
        self.tab = None
        # Green for a while after a good backup, even if there are folders to
        # decide about, so that success can be seen.
        self.success = QTimer(self, singleShot=True, interval=SHOW_SUCCESS)
        self.success.timeout.connect(lambda: self.update(self.window.issues))
        window.succeeded.connect(self._succeeded)
        window.health.connect(self.update)
        window.jobs.started.connect(self._busy)
        window.jobs.progress.connect(lambda _: self.icon.setToolTip(
            "SnapKeeper: " + window.plain_status()))
        self.update(window.issues)
        self.icon.show()

    def _clicked(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.window.bring_up()

    def _message_clicked(self):
        self.window.bring_up(self.tab)

    def _set(self, kind, text):
        self.kind = kind
        self.icon.setIcon(self.icons[kind])
        self.window.setWindowIcon(self.icons[kind])
        self.summary.setText(text if len(text) < 80 else text[:77] + "…")
        tip = "SnapKeeper: " + text         # Windows cuts tips at 127 characters
        self.icon.setToolTip(tip if len(tip) < 125 else tip[:124] + "…")
        self.stop.setVisible(kind == "busy")
        self.go.setVisible(kind != "busy")

    def _succeeded(self, text, automatic):
        if any(i.level == BAD for i in self.window.issues):
            return
        self.success.start()
        self._set("good", "Backup complete. " + text.replace("\n", "; "))
        if not automatic and not self.window.isActiveWindow():
            self.tab = "history"
            self.message("Backup complete", text)

    def _busy(self, label):
        self.success.stop()
        self._set("busy", label)

    def update(self, issues):
        if self.window.jobs.busy:
            return
        level = max((i.level for i in issues), default=GOOD)
        if self.success.isActive():
            if level < BAD:
                self._announce(issues)
                return
            self.success.stop()
        more = f" (and {len(issues) - 1} more)" if len(issues) > 1 else ""
        self._set({GOOD: "good", WARN: "warn", BAD: "bad"}[level],
                  issues[0].text + more if issues else "Backups are healthy")
        self._announce(issues)

    def _announce(self, issues):
        """Say what's new, once; and repeat anything red daily until fixed."""
        said = set(json.loads(self.engine.setting("announced", "[]")))
        current = set().union(*(tokens(i) for i in issues)) if issues else set()
        news = [i for i in issues if tokens(i) - said]
        bad = [i for i in issues if i.level == BAD]
        last = self.engine.setting("reminded")
        if bad and (last is None or not timedelta(0) <= now() - when(last) < REMIND):
            news = bad + [i for i in news if i not in bad]
        if current != said:
            self.engine.set_setting("announced", json.dumps(sorted(current)))
        if not news:
            return
        if any(i.level == BAD for i in news):
            self.engine.set_setting("reminded", now().isoformat())
        if self.window.isActiveWindow():
            return                          # they can already see it
        self.tab = news[0].tab
        self.message("Backups have a problem" if news[0].level == BAD
                     else "SnapKeeper needs you", "\n".join(i.text for i in news[:3]),
                     news[0].level)

    def message(self, title, text, level=GOOD):
        kind = {GOOD: "good", WARN: "warn", BAD: "bad"}[level]
        self.icon.showMessage(title, text, self.icons[kind], 15000)
