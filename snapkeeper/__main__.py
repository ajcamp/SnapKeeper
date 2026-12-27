"""Start with: python -m snapkeeper [data folder]"""
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from . import firstrun
from .engine import Engine
from .ui.window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("SnapKeeper")
    data = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data")
    data.mkdir(parents=True, exist_ok=True)
    # A second copy would take the first one's running job for a crashed one.
    lock = QLockFile(str(data / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, "SnapKeeper", "SnapKeeper is already running.")
        return 1

    def crashed(kind, exc, tb):
        text = "".join(traceback.format_exception(kind, exc, tb))
        with open(data / "errors.log", "a", encoding="utf-8") as log:
            log.write(text + "\n")
        QMessageBox.critical(None, "SnapKeeper", f"Something went wrong:\n\n{exc}\n\n"
                             f"Details are in {data / 'errors.log'}")
    sys.excepthook = crashed
    engine = Engine(data)
    firstrun.apply(engine)
    window = MainWindow(engine)
    window.show()
    code = app.exec()
    engine.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
