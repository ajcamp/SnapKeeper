"""Start with: python -m snapkeeper [--hidden] [data folder]"""
import ctypes
import hashlib
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from . import autostart, firstrun
from .engine import Engine
from .helper import Helper
from .ui import splash
from .ui.tray import Tray
from .ui.window import MainWindow


def ask_running_copy(name, message=b"show"):
    """Ask the copy that's already running to show itself. True if it heard."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(1500):
        return False
    socket.write(message)
    socket.waitForBytesWritten(1500)
    socket.disconnectFromServer()
    return True


def listen(name, window):
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def connected():
        socket = server.nextPendingConnection()
        socket.disconnected.connect(socket.deleteLater)
        window.bring_up()
    server.newConnection.connect(connected)
    server.listen(name)
    return server


def offer_autostart(engine, window):
    """Asked once, the first time the window is opened."""
    if engine.setting("asked_autostart") or autostart.enabled():
        return
    engine.set_setting("asked_autostart", "yes")
    if QMessageBox.question(
            window, "SnapKeeper", "Start SnapKeeper when you sign in, so that daily backups run "
            "and problems reach you?\n\nIt sits in the tray by the clock. You can change this "
            "on the Schedule tab.") == QMessageBox.StandardButton.Yes:
        autostart.enable(True)
        window.schedule.refresh()


def main():
    args = [a for a in sys.argv[1:] if a != "--hidden"]
    hidden = "--hidden" in sys.argv
    # So the window shares a taskbar button with the pinned shortcut.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SnapKeeper")
    app = QApplication(sys.argv)
    app.setApplicationName("SnapKeeper")
    data = Path(args[0] if args else Path(__file__).resolve().parent.parent / "data").resolve()
    data.mkdir(parents=True, exist_ok=True)
    name = "SnapKeeper-" + hashlib.sha256(str(data).lower().encode()).hexdigest()[:16]
    # A second copy would take the first one's running job for a crashed one.
    lock = QLockFile(str(data / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if not hidden and not ask_running_copy(name):
            QMessageBox.information(None, "SnapKeeper", "SnapKeeper is already running.")
        return 0

    picture = None if hidden else splash.show()

    def crashed(kind, exc, tb):
        if picture:
            picture.close()     # it would cover the message
        text = "".join(traceback.format_exception(kind, exc, tb))
        with open(data / "errors.log", "a", encoding="utf-8") as log:
            log.write(text + "\n")
        QMessageBox.critical(None, "SnapKeeper", f"Something went wrong:\n\n{exc}\n\n"
                             f"Details are in {data / 'errors.log'}")
    sys.excepthook = crashed
    engine = Engine(data, helper=Helper())
    firstrun.apply(engine)
    window = MainWindow(engine)
    if QSystemTrayIcon.isSystemTrayAvailable() or hidden:
        # At sign-in the taskbar may not be ready; Qt adds the icon once it is.
        app.setQuitOnLastWindowClosed(False)
        window.tray = Tray(engine, window)
    server = listen(name, window)
    if not hidden:
        window.show()
        QTimer.singleShot(splash.SHOWN + 500, lambda: offer_autostart(engine, window))
    code = app.exec()
    server.close()
    engine.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
