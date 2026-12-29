"""The picture shown for a moment while the program starts."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen

NAME = "AJ Backup"
SIZE = QSize(500, 295)
SHOWN = 1800            # ms


def page(p, x, y, w, h, angle=0.0):
    """A sheet of paper with a folded corner and a few lines of text."""
    p.save()
    p.translate(x + w / 2, y + h / 2)
    p.rotate(angle)
    p.translate(-w / 2, -h / 2)
    fold = w * 0.3
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("white"))
    p.drawPolygon([QPointF(0, 0), QPointF(w - fold, 0), QPointF(w, fold), QPointF(w, h), QPointF(0, h)])
    p.setBrush(QColor("#b9d2ee"))
    p.drawPolygon([QPointF(w - fold, 0), QPointF(w, fold), QPointF(w - fold, fold)])
    p.setPen(QPen(QColor("#7fa9d8"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for n, end in enumerate((0.8, 0.8, 0.55)):
        line = h * (0.48 + 0.17 * n)
        p.drawLine(QPointF(w * 0.2, line), QPointF(w * end, line))
    p.restore()


def folder(p, x, y):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#e3a21a"))
    p.drawRoundedRect(QRectF(x, y, 52, 30), 6, 6)
    p.drawRoundedRect(QRectF(x, y + 12, 116, 72), 7, 7)
    page(p, x + 20, y - 4, 40, 52, -5)
    page(p, x + 56, y - 1, 40, 52, 6)
    front = QLinearGradient(0, y + 28, 0, y + 90)
    front.setColorAt(0, QColor("#ffd769"))
    front.setColorAt(1, QColor("#f5b932"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(front)
    p.drawRoundedRect(QRectF(x, y + 28, 116, 62), 7, 7)


def drive(p, x, y):
    """A portable drive, with a tick to say the files are safe."""
    p.setPen(Qt.PenStyle.NoPen)
    body = QLinearGradient(x, y, x, y + 104)
    body.setColorAt(0, QColor("#f4f7fb"))
    body.setColorAt(1, QColor("#c3cfdd"))
    p.setBrush(QColor("#8fa1b5"))
    p.drawRoundedRect(QRectF(x + 32, y + 98, 20, 14), 2, 2)     # its plug
    p.setBrush(body)
    p.drawRoundedRect(QRectF(x, y, 84, 104), 10, 10)
    p.setPen(QPen(QColor("#a9b8c8"), 2))
    p.drawLine(QPointF(x + 12, y + 80), QPointF(x + 72, y + 80))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#2f7fd6"))
    p.drawEllipse(QRectF(x + 62, y + 87, 8, 8))
    p.setBrush(QColor("#2e9e4f"))
    p.drawEllipse(QRectF(x + 20, y + 18, 44, 44))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("white"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.drawPolyline([QPointF(x + 32, y + 41), QPointF(x + 39, y + 48), QPointF(x + 52, y + 33)])


def picture(ratio=1.0):
    pix = QPixmap(SIZE * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    wide, high = SIZE.width(), SIZE.height()
    back = QLinearGradient(0, 0, wide, high)
    back.setColorAt(0, QColor("#2f7fd6"))
    back.setColorAt(1, QColor("#173f73"))
    shape = QPainterPath()
    shape.addRoundedRect(QRectF(0, 0, wide, high), 16, 16)
    p.fillPath(shape, back)
    # Files on their way from a folder to a drive.
    folder(p, 62, 52)
    for x, y, angle, solid in ((200, 62, -8, 0.5), (243, 50, 2, 0.75), (286, 62, 10, 1)):
        p.setOpacity(solid)
        page(p, x, y, 32, 42, angle)
    p.setOpacity(1)
    p.setPen(QPen(QColor(255, 255, 255, 200), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.drawLine(QPointF(200, 128), QPointF(320, 128))
    p.drawPolyline([QPointF(309, 118), QPointF(320, 128), QPointF(309, 138)])
    drive(p, 350, 38)
    font = QFont("Segoe UI")
    font.setPixelSize(46)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(QRectF(0, 172, wide, 62), Qt.AlignmentFlag.AlignCenter, NAME)
    font.setPixelSize(15)
    font.setWeight(QFont.Weight.Normal)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, 200))
    p.drawText(QRectF(0, 240, wide, 26), Qt.AlignmentFlag.AlignCenter, "Powered by Claude")
    p.end()
    return pix


def show():
    """Show it for a moment. The window opens behind it, so nothing waits."""
    splash = QSplashScreen(picture(QApplication.primaryScreen().devicePixelRatio()),
                           Qt.WindowType.WindowStaysOnTopHint)
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    splash.show()
    QApplication.processEvents()
    QTimer.singleShot(SHOWN, splash, splash.close)
    return splash
