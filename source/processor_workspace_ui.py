"""Shared native widgets for the reference desktop workspace."""
from PyQt6.QtCore import Qt, QSize, QPointF, QRectF
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy, QPushButton
from ui_components import label
from processor_art import processor_icon


def page_header(title, subtitle):
    widget = QWidget();widget.setObjectName('WorkspacePageHeader')
    row = QHBoxLayout(widget);row.setContentsMargins(0, 0, 0, 0);row.setSpacing(18)
    text = QVBoxLayout();text.setSpacing(6)
    widget.title = label(title, 'ProcessorTitle')
    widget.subtitle = label(subtitle, 'ProcessorSubtitle', wrap=True)
    text.addWidget(widget.title);text.addWidget(widget.subtitle);row.addLayout(text, 1)
    widget.state = label('本地工作区', 'WorkspacePageState')
    row.addWidget(widget.state, alignment=Qt.AlignmentFlag.AlignBottom)
    widget.setMinimumHeight(68)
    return widget


def section_header(title, icon, detail=''):
    widget = QWidget();widget.setObjectName('WorkspaceSectionHeader')
    row = QHBoxLayout(widget);row.setContentsMargins(0, 0, 0, 0);row.setSpacing(10)
    mark = QLabel();mark.setPixmap(processor_icon(icon, size=20).pixmap(20,20));mark.setFixedSize(20,20)
    row.addWidget(mark);row.addWidget(label(title, 'ProcessorHeading'))
    widget.detail = label(detail, 'Muted');row.addWidget(widget.detail);row.addStretch()
    widget.setMinimumHeight(26)
    return widget


def field_box(caption, control):
    widget = QWidget();widget.setObjectName('WorkspaceField')
    box = QVBoxLayout(widget);box.setContentsMargins(0,0,0,0);box.setSpacing(8)
    name = label(caption,'WorkspaceFieldLabel');name.setBuddy(control)
    box.addWidget(name);box.addWidget(control)
    return widget


def divider():
    widget=QWidget();widget.setObjectName('WorkspaceDivider');widget.setFixedHeight(1)
    return widget


class WorkspaceEye(QWidget):
    def __init__(self, parent=None, color='#8CD6FC'):
        super().__init__(parent);self.color=color
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)

    def sizeHint(self):return QSize(40,40)

    def paintEvent(self,event):
        p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side=min(self.width(),self.height());p.translate((self.width()-side)/2,(self.height()-side)/2);p.scale(side/64,side/64)
        p.setPen(QPen(QColor(self.color),3.2,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        eye=QPainterPath(QPointF(4,32));eye.cubicTo(18,9,46,9,60,32);eye.cubicTo(46,55,18,55,4,32);p.drawPath(eye)
        p.drawEllipse(QPointF(32,32),12,12);p.drawEllipse(QPointF(32,32),4.5,4.5)
        for sy in (-1,1):
            arc=QPainterPath(QPointF(7,32+sy*17));arc.cubicTo(20,32+sy*32,44,32+sy*32,57,32+sy*17);p.drawPath(arc)


class WorkspaceNavButton(QPushButton):
    def paintEvent(self,event):
        super().paintEvent(event)
        if self.isChecked():
            p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing);p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor('#367DDF'));p.drawEllipse(QPointF(self.width()-15,self.height()/2),7,7)
            p.setBrush(QColor('#9BDDFF'));p.drawEllipse(QPointF(self.width()-15,self.height()/2),3,3)


class AboutHero(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.setObjectName('WorkspaceAboutHero')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def paintEvent(self,event):
        from PyQt6.QtWidgets import QStyle, QStyleOption
        option=QStyleOption();option.initFrom(self)
        p=QPainter(self);self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget,option,p,self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self.width()-220,self.height()-220);p.scale(4.5,4.5)
        p.setPen(QPen(QColor('#244F85'),2.8,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin));p.setBrush(Qt.BrushStyle.NoBrush)
        eye=QPainterPath(QPointF(2,28));eye.cubicTo(18,3,42,3,58,28);eye.cubicTo(42,53,18,53,2,28);p.drawPath(eye)
        p.drawEllipse(QPointF(30,28),13,13);p.drawEllipse(QPointF(30,28),5,5)
        for sy in (-1,1):
            arc=QPainterPath(QPointF(5,28+sy*18));arc.cubicTo(20,28+sy*34,42,28+sy*34,56,28+sy*18);p.drawPath(arc)
