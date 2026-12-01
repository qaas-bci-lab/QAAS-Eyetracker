"""Second-precise time editors and a continuous, two-handle analysis range."""
from __future__ import annotations

import math
import re

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QValidator
from PyQt6.QtWidgets import QAbstractButton, QDoubleSpinBox, QSizePolicy, QWidget


def format_time(seconds):
    milliseconds = round(max(0., float(seconds)) * 1000)
    minutes, remainder = divmod(milliseconds, 60_000)
    whole_seconds, fraction = divmod(remainder, 1000)
    result = f'{minutes}:{whole_seconds:02d}'
    return result + (f'.{fraction:03d}'.rstrip('0') if fraction else '')


def parse_time(text):
    """Read m:ss[.fff], or an unadorned count of seconds."""
    text = text.strip()
    if re.fullmatch(r'\d+:\d{1,2}(?:\.\d{1,3})?', text):
        minutes, seconds = text.split(':')
        if float(seconds) >= 60:
            raise ValueError('秒数应小于 60')
        return int(minutes) * 60. + float(seconds)
    if re.fullmatch(r'\d+(?:\.\d{1,3})?', text):
        return float(text)
    raise ValueError('请输入分:秒，例如 7:12')


class TimeEdit(QDoubleSpinBox):
    """Expose floating-point seconds while rendering a duration without hour wrap."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDecimals(3)
        self.setRange(0., 864_000.)
        self.setSingleStep(1.)
        self.setKeyboardTracking(False)
        self.setMinimumWidth(108)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAccessibleName('时间，分和秒')
        self.setToolTip('分:秒，例如 7:12。也可输入秒数。')

    def textFromValue(self, value):
        return format_time(value)

    def valueFromText(self, text):
        try:
            return parse_time(text)
        except ValueError:
            return self.value()

    def validate(self, text, position):
        stripped = text.strip()
        if stripped == '' or re.fullmatch(r'\d+:', stripped) or re.fullmatch(r'\d+(?::\d{1,2})?\.', stripped):
            return QValidator.State.Intermediate, text, position
        try:
            value = parse_time(stripped)
        except ValueError:
            return QValidator.State.Invalid, text, position
        if self.minimum() <= value <= self.maximum():
            return QValidator.State.Acceptable, text, position
        return QValidator.State.Intermediate, text, position


class _RangeHandle(QAbstractButton):
    def __init__(self, owner, start):
        super().__init__(owner)
        self.owner = owner
        self.start = start
        self.setFixedSize(28, 32)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setAccessibleName('起点' if start else '终点')
        self._drag_offset = None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        if self.hasFocus() and self.isEnabled():
            painter.setPen(QPen(QColor('#A3BDFF'), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, 12., 12.)
        fill = '#FFFFFF' if self.start else '#2362FF'
        border = '#A9BCE5' if self.start else '#2362FF'
        if not self.isEnabled():
            fill, border = ('#FFFFFF', '#CFD8EC') if self.start else ('#ADBFEB', '#ADBFEB')
        painter.setPen(QPen(QColor(border), 2))
        painter.setBrush(QColor(fill))
        painter.drawEllipse(center, 8., 8.)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.raise_()
            self._drag_offset = event.position().x() - self.width() / 2
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            x = self.owner.mapFromGlobal(event.globalPosition().toPoint()).x() - self._drag_offset
            self.owner._move_handle(self.start, self.owner._time_at(x))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        step = .001 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.
        value = self.owner.startValue() if self.start else self.owner.endValue()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            value -= step
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            value += step
        elif key == Qt.Key.Key_PageDown:
            value -= 10.
        elif key == Qt.Key.Key_PageUp:
            value += 10.
        elif key == Qt.Key.Key_Home:
            value = 0.
        elif key == Qt.Key.Key_End:
            value = self.owner.maximum()
        else:
            super().keyPressEvent(event)
            return
        self.owner._move_handle(self.start, value)
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.raise_()
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()


class TimeRangeSlider(QWidget):
    """A blue selection track with white start and blue end handles, in seconds."""
    rangeChanged = pyqtSignal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._maximum = 720.
        self._start = 0.
        self._end = 480.
        self._track_drag = None
        self.setMinimumSize(100, 36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName('分析时段')
        self.start_handle = _RangeHandle(self, True)
        self.end_handle = _RangeHandle(self, False)
        self.setFocusProxy(self.start_handle)
        self._position_handles()

    def sizeHint(self):
        return QSize(300, 36)

    def maximum(self):
        return self._maximum

    def startValue(self):
        return self._start

    def endValue(self):
        return self._end

    def setMaximum(self, seconds):
        seconds = float(seconds)
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError('时段上限必须为非负秒数')
        self._maximum = round(seconds, 3)
        self.setRange(self._start, self._end)

    def setRange(self, start_s, end_s):
        start, end = float(start_s), float(end_s)
        if not math.isfinite(start) or not math.isfinite(end):
            raise ValueError('起止时间必须为有限秒数')
        gap = min(.001, self._maximum)
        start = round(min(max(0., start), max(0., self._maximum - gap)), 3)
        end = round(min(max(start + gap, end), self._maximum), 3)
        changed = (start, end) != (self._start, self._end)
        self._start, self._end = start, end
        self._position_handles()
        self.update()
        if changed:
            self.rangeChanged.emit(start, end)

    def _track_bounds(self):
        half = self.start_handle.width() / 2
        return half, max(half, self.width() - half)

    def _x_at(self, value):
        left, right = self._track_bounds()
        return left + (right - left) * value / self._maximum if self._maximum else left

    def _time_at(self, x):
        left, right = self._track_bounds()
        fraction = (x - left) / (right - left) if right > left else 0.
        return round(min(1., max(0., fraction)) * self._maximum, 3)

    def _position_handles(self):
        for handle, value in ((self.start_handle, self._start), (self.end_handle, self._end)):
            handle.move(round(self._x_at(value) - handle.width() / 2),
                        round((self.height() - handle.height()) / 2))
            handle.setAccessibleDescription(format_time(value))
            handle.setToolTip(('起点 ' if handle.start else '终点 ') + format_time(value))
            handle.update()

    def _move_handle(self, start, value):
        gap = min(.001, self._maximum)
        if start:
            self.setRange(min(value, self._end - gap), self._end)
        else:
            self.setRange(self._start, max(value, self._start + gap))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_handles()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, right = self._track_bounds()
        y = self.height() / 2 - 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#E3EAFB'))
        painter.drawRoundedRect(QRectF(left, y, right - left, 4), 2, 2)
        painter.setBrush(QColor('#6996FF' if self.isEnabled() else '#C2CFEC'))
        start, end = self._x_at(self._start), self._x_at(self._end)
        painter.drawRoundedRect(QRectF(start, y, end - start, 4), 2, 2)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        x = event.position().x()
        self._track_drag = abs(x - self._x_at(self._start)) < abs(x - self._x_at(self._end))
        handle = self.start_handle if self._track_drag else self.end_handle
        handle.setFocus(Qt.FocusReason.MouseFocusReason)
        handle.raise_()
        self._move_handle(self._track_drag, self._time_at(x))
        event.accept()

    def mouseMoveEvent(self, event):
        if self._track_drag is not None:
            self._move_handle(self._track_drag, self._time_at(event.position().x()))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._track_drag = None
        event.accept()
