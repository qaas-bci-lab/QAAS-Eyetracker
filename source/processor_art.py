"""Scalable blue illustrations and toolbar icons for the processor."""
from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import (QColor, QIcon, QLinearGradient, QPainter, QPainterPath,
                         QPen, QPixmap, QRadialGradient)
from PyQt6.QtWidgets import QSizePolicy, QWidget

from ui_symbols import ICON_NAMES, icon


def _path(start, *segments, closed=False):
    path = QPainterPath(QPointF(*start))
    for segment in segments:
        if len(segment) == 2:
            path.lineTo(*segment)
        elif len(segment) == 4:
            path.quadTo(*segment)
        else:
            path.cubicTo(*segment)
    if closed:
        path.closeSubpath()
    return path


def _pen(color, width):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _gradient(start, end, *colors):
    fill = QLinearGradient(QPointF(*start), QPointF(*end))
    for index, color in enumerate(colors):
        fill.setColorAt(index / (len(colors) - 1), QColor(color))
    return fill


def _dot(painter, x, y, radius, color):
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(QPointF(x, y), radius, radius)


def _halo(painter, x, y, radius):
    glow = QRadialGradient(QPointF(x, y), radius)
    glow.setColorAt(0, QColor('#B4CAFC'))
    glow.setColorAt(.65, QColor('#69D0DFFF'))
    glow.setColorAt(1, QColor('#00DEE8FF'))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(glow)
    painter.drawEllipse(QPointF(x, y), radius, radius)


def _brain(painter):
    stem = _path((98, 72), (126, 72), (117, 85, 121, 100, 112, 107),
                 (110, 93, 101, 95, 98, 72), closed=True)
    painter.fillPath(stem, _gradient((97, 74), (121, 106), '#9BB8FA', '#E9F0FF'))
    cortex = _path((51, 78), (37, 79, 33, 69, 38, 61), (31, 52, 37, 41, 45, 39),
                   (45, 27, 54, 24, 63, 25), (65, 17, 77, 12, 88, 18),
                   (95, 11, 106, 12, 113, 19), (124, 18, 133, 26, 134, 35),
                   (145, 39, 149, 49, 144, 59), (151, 69, 145, 80, 133, 82),
                   (128, 91, 115, 94, 106, 88), (99, 96, 85, 94, 79, 88),
                   (66, 92, 56, 87, 51, 78), closed=True)
    painter.setPen(_pen('#D5E2FE', 1.1))
    painter.setBrush(_gradient((53, 25), (132, 88), '#EAF1FF', '#BACFFE', '#8CADF7'))
    painter.drawPath(cortex)
    contours = (
        _path((87, 19), (96, 25, 87, 33, 91, 39), (97, 49, 86, 50, 89, 59), (92, 68, 85, 78, 80, 85)),
        _path((62, 26), (59, 38, 69, 39, 76, 33), (82, 31, 84, 37, 81, 42)),
        _path((46, 39), (55, 37, 59, 41, 58, 47), (56, 56, 63, 60, 71, 57), (77, 55, 81, 61, 76, 67)),
        _path((39, 61), (45, 62, 47, 58, 47, 53)),
        _path((52, 77), (58, 68, 69, 73, 70, 80)),
        _path((113, 20), (109, 28, 112, 31, 119, 34), (126, 36, 128, 41, 125, 46)),
        _path((97, 34), (104, 34, 107, 39, 106, 45), (105, 52, 113, 54, 119, 51)),
        _path((134, 36), (129, 45, 138, 49, 138, 55), (137, 64, 127, 63, 121, 63),
              (113, 62, 111, 70, 115, 76)),
        _path((90, 65), (99, 59, 105, 64, 102, 71), (99, 78, 105, 81, 109, 84)),
        _path((133, 80), (130, 72, 124, 74, 120, 80)),
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#9DB7F2', 2.5))
    painter.save()
    painter.translate(.3, .8)
    for contour in contours:
        painter.drawPath(contour)
    painter.restore()
    painter.setPen(_pen('#EAF0FE', 1.55))
    for contour in contours:
        painter.drawPath(contour)


def _brain_orbit(painter):
    _halo(painter, 92, 61, 57)
    orbit_back = _path((22, 70), (48, 45, 146, 37, 154, 54))
    painter.setPen(_pen('#BCD0FB', 1.15))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(orbit_back)
    _brain(painter)
    orbit_front = _path((22, 70), (5, 91, 51, 103, 112, 82), (139, 72, 156, 65, 154, 54))
    painter.setPen(_pen('#85A6F1', 1.5))
    painter.drawPath(orbit_front)
    for x, y, radius, color in ((55, 93, 4.7, '#8EAEF4'), (148, 35, 3.8, '#9AB7F9'),
                                 (150, 89, 3.5, '#9DB9F7'), (26, 73, 2.2, '#BACEFC')):
        _dot(painter, x, y, radius, color)


def _monitor_art(painter):
    _halo(painter, 95, 83, 77)
    head = _path((11, 165), (14, 146, 31, 137, 56, 130), (65, 127, 67, 118, 64, 111),
                 (47, 114, 31, 111, 30, 103), (29, 98, 24, 99, 25, 94),
                 (25, 91, 21, 90, 22, 86), (11, 85, 10, 80, 15, 74),
                 (25, 64, 24, 55, 31, 43), (40, 15, 69, 6, 97, 12),
                 (126, 17, 145, 39, 144, 66), (143, 91, 128, 105, 116, 116),
                 (109, 129, 118, 144, 132, 165), closed=True)
    painter.fillPath(head, _gradient((45, 26), (112, 164), '#B5CBFB', '#D1DFFE', '#E5EDFF'))
    painter.save()
    painter.setClipPath(head)
    painter.translate(10, 7)
    painter.scale(.88, .76)
    _brain(painter)
    painter.restore()

    signal = _path((28, 69), (55, 84, 78, 65, 96, 77), (120, 91, 128, 92, 143, 71),
                   (159, 57), (173, 67), (194, 53))
    painter.setPen(_pen('#94B2F5', 1.55))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(signal)
    for x, y, r in ((159, 57, 3.4), (173, 67, 2.7), (194, 53, 3.9), (170, 39, 2.5)):
        _dot(painter, x, y, r, '#97B5F7')
    almond = _path((55, 77), (67, 65, 76, 65, 89, 77), (76, 89, 67, 89, 55, 77), closed=True)
    painter.setPen(_pen('#F7F9FF', 1.4))
    painter.setBrush(_gradient((58, 67), (87, 89), '#EEF3FF', '#BACFFE'))
    painter.drawPath(almond)
    _dot(painter, 72, 77, 6, '#83A5F2')
    _dot(painter, 74, 75, 1.75, '#FFFFFF')

    stand = _path((145, 148), (165, 148), (162, 164), (171, 165), (173, 168, 170, 169),
                  (133, 169), (128, 168, 132, 165), (141, 164), closed=True)
    painter.fillPath(stand, _gradient((142, 150), (152, 171), '#D0DFFF', '#A1BDFC'))
    display = _path((118, 88), (201, 80), (205, 81, 204, 86), (193, 149),
                    (192, 154, 188, 154), (107, 153), (103, 152, 104, 147),
                    (114, 94), (115, 89, 118, 88), closed=True)
    painter.setPen(_pen('#F9FBFF', 2.6))
    painter.setBrush(_gradient((117, 87), (194, 154), '#FAFCFF', '#CCDBFC'))
    painter.drawPath(display)
    screen = _path((122, 95), (196, 88), (187, 145), (111, 146), closed=True)
    painter.fillPath(screen, _gradient((125, 96), (189, 145), '#A0BBF7', '#BDD0FB'))
    painter.save()
    painter.setClipPath(screen)
    painter.setPen(_pen('#66FFFFFF', .8))
    for y in (106, 117, 128, 139):
        painter.drawLine(QPointF(111, y), QPointF(194, y - 3))
    for x in (125, 139, 153, 167, 181):
        painter.drawLine(QPointF(x, 91), QPointF(x - 9, 148))
    trend = _path((117, 134), (128, 127), (138, 131), (148, 121), (155, 123),
                  (165, 109), (172, 119), (178, 122), (187, 108))
    painter.setPen(_pen('#F8FAFF', 1.75))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(trend)
    painter.restore()


class ProcessorLogo(QWidget):
    """Two flowing gaze traces rendered crisply at any display scale."""

    def __init__(self, parent=None, color='#FFFFFF'):
        super().__init__(parent)
        self.color = color
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def sizeHint(self):
        return QSize(66, 48)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = min(self.width() / 66, self.height() / 48)
        painter.translate((self.width() - 66 * scale) / 2, (self.height() - 48 * scale) / 2)
        painter.scale(scale, scale)
        painter.setPen(_pen(self.color, 3.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(_path((10, 31), (16, 40, 22, 34, 28, 26),
                               (34, 17, 40, 8, 48, 12), (51, 13, 53, 15, 55, 17)))
        painter.drawPath(_path((18, 22), (22, 7, 30, 9, 35, 16),
                               (42, 26, 48, 37, 56, 23)))
        painter.end()


class ProcessorIllustration(QWidget):
    def __init__(self, illustration, parent=None):
        super().__init__(parent)
        if illustration == 'brain':
            self._design_size, self._paint = QSize(168, 114), _brain_orbit
        elif illustration == 'monitor':
            self._design_size, self._paint = QSize(212, 177), _monitor_art
        else:
            raise ValueError(f'Unknown processor illustration: {illustration}')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def sizeHint(self):
        return self._design_size

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self._design_size.width(), self._design_size.height()
        scale = min(self.width() / width, self.height() / height)
        painter.translate((self.width() - width * scale) / 2, (self.height() - height * scale) / 2)
        painter.scale(scale, scale)
        self._paint(painter)
        painter.end()


def _extra_icon(painter, name):
    if name == 'edit':
        painter.drawPath(_path((4,16),(16,4),(20,8),(8,20),(3,21),(4,16),closed=True))
        painter.drawLine(QPointF(13,7),QPointF(17,11));painter.drawLine(QPointF(4,16),QPointF(8,20))
    elif name == 'monitor':
        painter.drawRoundedRect(QRectF(3,4,18,13),1.5,1.5)
        painter.drawLine(QPointF(12,17),QPointF(12,21));painter.drawLine(QPointF(8,21),QPointF(16,21))
    elif name == 'video':
        painter.drawRoundedRect(QRectF(3,6,12,12),2,2)
        painter.drawPath(_path((15,10),(21,7),(21,17),(15,14),closed=True))
    elif name == 'refresh':
        painter.drawPath(_path((19,9),(16,3,8,3,5,8),(1,15,8,22,15,19),(19,17,20,14)))
        painter.drawPath(_path((19,4),(19,9),(14,9)))
    elif name == 'database':
        painter.drawEllipse(QRectF(4,3,16,6))
        painter.drawPath(_path((4,6),(4,18),(4,22,20,22,20,18),(20,6)))
        painter.drawPath(_path((4,12),(4,16,20,16,20,12)))
    elif name == 'archive':
        painter.drawRoundedRect(QRectF(3,4,18,5),1,1)
        painter.drawPath(_path((5,9),(5,20),(19,20),(19,9)))
        painter.drawLine(QPointF(9,13),QPointF(15,13))
    elif name == 'scan':
        for x,y,dx,dy in ((3,3,1,1),(21,3,-1,1),(3,21,1,-1),(21,21,-1,-1)):
            painter.drawPath(_path((x+5*dx,y),(x,y),(x,y+5*dy)))
    elif name == 'help':
        painter.drawEllipse(QRectF(3,3,18,18));painter.drawPath(_path((9,9),(9,5,16,5,15,10),(14,12,12,11,12,15)));painter.drawPoint(QPointF(12,18))
    elif name == 'flask':
        painter.drawPath(_path((8, 3), (16, 3)))
        painter.drawPath(_path((10, 3), (10, 9), (4.5, 18.5), (3.5, 21, 6, 21),
                               (18, 21), (20.5, 21, 19.5, 18.5), (14, 9), (14, 3)))
        painter.drawLine(QPointF(8, 15), QPointF(16, 15))
    elif name == 'clock':
        painter.drawEllipse(QRectF(3, 3, 18, 18))
        painter.drawPath(_path((12, 6.5), (12, 12), (16, 14.5)))
    elif name == 'sliders':
        for y, x in ((6, 15), (12, 8), (18, 15)):
            painter.drawLine(QPointF(3, y), QPointF(x - 2.3, y))
            painter.drawLine(QPointF(x + 2.3, y), QPointF(21, y))
            painter.drawEllipse(QPointF(x, y), 2.3, 2.3)
    elif name == 'chevron-right':
        painter.drawPath(_path((9, 6), (15, 12), (9, 18)))
    elif name == 'chevron-down':
        painter.drawPath(_path((6, 9), (12, 15), (18, 9)))
    elif name == 'search':
        painter.drawEllipse(QRectF(3.5, 3.5, 13, 13))
        painter.drawLine(QPointF(15, 15), QPointF(21, 21))
    elif name == 'info':
        painter.drawEllipse(QRectF(3, 3, 18, 18))
        painter.drawLine(QPointF(12, 11), QPointF(12, 16.5))
        painter.drawPoint(QPointF(12, 7.5))
    elif name == 'layers':
        painter.drawPath(_path((3, 8), (12, 3), (21, 8), (12, 13), closed=True))
        for y in (12, 16):
            painter.drawPath(_path((3, y), (12, y + 5), (21, y)))
    elif name in ('cpu', 'gpu'):
        painter.drawRoundedRect(QRectF(5.5, 5.5, 13, 13), 1.8, 1.8)
        painter.drawRect(QRectF(9, 9, 6, 6))
        for offset in (8.5, 12, 15.5):
            painter.drawLine(QPointF(offset, 3), QPointF(offset, 5.5))
            painter.drawLine(QPointF(offset, 18.5), QPointF(offset, 21))
            painter.drawLine(QPointF(3, offset), QPointF(5.5, offset))
            painter.drawLine(QPointF(18.5, offset), QPointF(21, offset))
    elif name == 'code':
        painter.drawPath(_path((8, 7), (3, 12), (8, 17)))
        painter.drawPath(_path((16, 7), (21, 12), (16, 17)))
        painter.drawLine(QPointF(14, 5), QPointF(10, 19))
    elif name == 'link':
        painter.drawPath(_path((8, 13), (5, 16), (3, 18, 6, 21, 8, 19), (12, 15), (13, 13, 12, 11)))
        painter.drawPath(_path((16, 11), (19, 8), (21, 6, 18, 3, 16, 5), (12, 9), (11, 11, 12, 13)))
        painter.drawLine(QPointF(9, 15), QPointF(15, 9))
    elif name == 'activity':
        painter.drawPath(_path((2, 12), (7, 12), (10, 5), (13, 19), (16, 12), (22, 12)))
    elif name == 'list':
        painter.drawRoundedRect(QRectF(5, 4.5, 14, 17), 2, 2)
        painter.drawRoundedRect(QRectF(9, 3, 6, 4), 1, 1)
        for y in (11, 15, 18):
            painter.drawLine(QPointF(8, y), QPointF(16, y))
    elif name == 'users':
        painter.drawEllipse(QRectF(5.5, 4.5, 6.5, 6.5))
        painter.drawPath(_path((3, 20), (3, 12, 15, 12, 15, 20)))
        painter.drawPath(_path((15, 5), (20, 5, 20, 11, 15, 11)))
        painter.drawPath(_path((17, 14), (20, 14, 21, 17, 21, 20)))
    elif name == 'brain':
        painter.scale(.14, .18)
        _brain_orbit(painter)
    else:
        raise ValueError(f'Unknown processor icon: {name}')


@lru_cache(maxsize=128)
def _icon(name, color, size):
    result = QIcon()
    for ratio in (1, 2):
        pixmap = QPixmap(size * ratio, size * ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size * ratio / 24, size * ratio / 24)
        painter.setPen(_pen(color, 1.65))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        _extra_icon(painter, name)
        painter.end()
        pixmap.setDevicePixelRatio(ratio)
        result.addPixmap(pixmap)
    return result


def processor_icon(name, color='#245BFF', size=20):
    if name in ICON_NAMES:
        return icon(name, color, size)
    return QIcon(_icon(name, color, size))
