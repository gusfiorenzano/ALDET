"""
ALDET's own line icons, drawn with QPainter on a 24-unit grid (rounded 1.7-unit strokes), so they
need no image files and take any color: icon("play", COLORS["text_muted"]).
"""

from typing import Callable, Dict, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_Draw = Callable[[QPainter], None]


def _line(p: QPainter, *pts: Tuple[float, float]) -> None:
    path = QPainterPath(QPointF(*pts[0]))
    for pt in pts[1:]:
        path.lineTo(QPointF(*pt))
    p.drawPath(path)


def _home(p: QPainter) -> None:
    _line(p, (3.5, 11), (12, 4), (20.5, 11))
    _line(p, (6, 9.5), (6, 20), (18, 20), (18, 9.5))
    _line(p, (10, 20), (10, 14.5), (14, 14.5), (14, 20))


def _folder(p: QPainter) -> None:
    _line(p, (3, 7), (3, 19), (21, 19), (21, 8.5), (12, 8.5), (10, 5.5), (3, 5.5), (3, 7))


def _system(p: QPainter) -> None:  # a gauge: everything installed?
    p.drawArc(QRectF(3.5, 5.5, 17, 17), 0 * 16, 180 * 16)
    _line(p, (3.5, 14), (20.5, 14))
    _line(p, (12, 14), (15.5, 9))
    p.drawEllipse(QPointF(12, 14), 0.9, 0.9)


def _key(p: QPainter) -> None:
    p.drawEllipse(QPointF(8, 14), 4, 4)
    _line(p, (11, 11), (20, 3.5))
    _line(p, (17, 6.5), (19.5, 9))
    _line(p, (14.5, 8.5), (16.5, 10.5))


def _files(p: QPainter) -> None:
    _line(p, (8, 3.5), (15, 3.5), (19.5, 8), (19.5, 18), (8, 18), (8, 3.5))
    _line(p, (15, 3.5), (15, 8), (19.5, 8))
    _line(p, (8, 7), (4.5, 7), (4.5, 21), (16, 21), (16, 18))


def _wand(p: QPainter) -> None:
    _line(p, (4, 20), (15, 9))
    _line(p, (13, 7), (17, 11))
    _line(p, (18, 3), (18, 6))
    _line(p, (16.5, 4.5), (19.5, 4.5))
    _line(p, (7, 4), (7, 6.5))
    _line(p, (5.75, 5.25), (8.25, 5.25))
    _line(p, (20, 13), (20, 15.5))
    _line(p, (18.75, 14.25), (21.25, 14.25))


def _pen(p: QPainter) -> None:
    _line(p, (4, 20), (4.8, 16), (15.5, 5.3), (18.7, 8.5), (8, 19.2), (4, 20))
    _line(p, (13.5, 7.3), (16.7, 10.5))
    _line(p, (12, 20), (20, 20))


def _play(p: QPainter) -> None:
    _line(p, (7, 4.5), (19, 12), (7, 19.5), (7, 4.5))


def _audit(p: QPainter) -> None:  # clipboard with a check
    p.drawRoundedRect(QRectF(5, 5, 14, 16), 2, 2)
    p.drawRoundedRect(QRectF(9, 3, 6, 3.5), 1, 1)
    _line(p, (8.5, 13.5), (11, 16), (15.5, 11))


def _clock(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
    _line(p, (12, 7), (12, 12), (15.5, 14))


def _logs(p: QPainter) -> None:  # terminal window
    p.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2.5, 2.5)
    _line(p, (7, 9.5), (9.5, 12), (7, 14.5))
    _line(p, (12, 14.5), (16.5, 14.5))


def _sidebar(p: QPainter) -> None:
    p.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2.5, 2.5)
    _line(p, (9, 4.5), (9, 19.5))


def _chevron_right(p: QPainter) -> None:
    _line(p, (9.5, 6), (15.5, 12), (9.5, 18))


def _chevron_down(p: QPainter) -> None:
    _line(p, (6.5, 9.5), (12, 15), (17.5, 9.5))


def _arrow_right(p: QPainter) -> None:
    _line(p, (4.5, 12), (19, 12))
    _line(p, (13, 6), (19, 12), (13, 18))


def _arrow_left(p: QPainter) -> None:
    _line(p, (19.5, 12), (5, 12))
    _line(p, (11, 6), (5, 12), (11, 18))


def _check(p: QPainter) -> None:
    _line(p, (5, 12.5), (10, 17.5), (19, 7))


def _check_circle(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
    _line(p, (8.3, 12.3), (11, 15), (15.8, 9.5))


def _alert(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
    _line(p, (12, 7.5), (12, 12.8))
    p.drawEllipse(QPointF(12, 16.2), 0.35, 0.35)


def _circle_dash(p: QPainter) -> None:
    p.drawEllipse(QPointF(12, 12), 8.5, 8.5)
    _line(p, (8.5, 12), (15.5, 12))


def _gauge(p: QPainter) -> None:  # quota
    p.drawArc(QRectF(3.5, 4, 17, 17), -30 * 16, 240 * 16)
    _line(p, (12, 12.5), (15.5, 8.5))


_ICONS: Dict[str, _Draw] = {
    "home": _home, "folder": _folder, "system": _system, "key": _key, "files": _files, "wand": _wand,
    "pen": _pen, "play": _play, "audit": _audit, "clock": _clock, "logs": _logs, "sidebar": _sidebar,
    "chevron_right": _chevron_right, "chevron_down": _chevron_down, "arrow_right": _arrow_right,
    "arrow_left": _arrow_left, "check": _check, "check_circle": _check_circle, "alert": _alert,
    "circle_dash": _circle_dash, "gauge": _gauge,
}

_CACHE: Dict[Tuple[str, str, int], QIcon] = {}


def pixmap(name: str, color: str, size: int = 18, ratio: float = 2.0) -> QPixmap:
    px = int(size * ratio)
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(px / 24.0, px / 24.0)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    _ICONS[name](p)
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def icon(name: str, color: str, size: int = 18) -> QIcon:
    key = (name, color, size)
    if key not in _CACHE:
        _CACHE[key] = QIcon(pixmap(name, color, size))
    return _CACHE[key]
