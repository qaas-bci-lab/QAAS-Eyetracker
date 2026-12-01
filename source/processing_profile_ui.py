"""Compact editing of named screen and camera geometry for offline processing."""
import copy
import uuid

from PyQt6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QLabel, QSpinBox,
                             QGridLayout, QHBoxLayout, QLineEdit, QMessageBox,
                             QScrollArea, QSlider, QTabWidget, QVBoxLayout, QWidget)

from processing_profiles import DEFAULT_STFT_WINDOW_S, MAX_STFT_WINDOW_S, MIN_STFT_WINDOW_S, camera_geometry_status, default_profile, validate_profile
from ui_components import button, label
from ui_symbols import icon
from processor_workspace_ui import page_header, section_header, field_box, divider


def _numeric_text_layout(field):
    # Styled NoButtons can collapse Qt's edit field to one pixel. Retain the
    # normal edit layout and hide only the two step controls.
    field.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
    field.setStyleSheet(
        'QSpinBox::up-button,QSpinBox::down-button,QDoubleSpinBox::up-button,QDoubleSpinBox::down-button '
        '{ width:0px; height:0px; border:none; } '
        'QSpinBox::up-arrow,QSpinBox::down-arrow,QDoubleSpinBox::up-arrow,QDoubleSpinBox::down-arrow '
        '{ image:none; width:0px; height:0px; } '
        'QSpinBox QLineEdit,QDoubleSpinBox QLineEdit '
        '{ padding:0; margin:0; border:0; min-height:0; background:transparent; }')
    field.lineEdit().setTextMargins(11, 0, 6, 0)


class ToggleSwitch(QAbstractButton):
    """A keyboard-accessible switch with a short, sliding thumb animation."""

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self._position = 0.0
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(56, 36)
        self._animation = QPropertyAnimation(self, b'position', self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._changed)
        self.setChecked(bool(checked))
        self._changed(bool(checked))

    def sizeHint(self):
        return QSize(56, 36)

    @pyqtProperty(float)
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        self._position = float(value)
        self.update()

    def _changed(self, checked):
        self._animation.stop()
        self.setAccessibleDescription('已开启' if checked else '已关闭')
        self.setToolTip('已开启' if checked else '已关闭')
        if self.isVisible():
            self._animation.setStartValue(self._position)
            self._animation.setEndValue(float(checked))
            self._animation.start()
        else:
            self.position = float(checked)

    def set_checked_immediately(self, checked):
        """Reload a stored preference without emitting a user-change signal."""
        blocked = self.blockSignals(True)
        self.setChecked(bool(checked))
        self.blockSignals(blocked)
        self._animation.stop()
        self.position = float(checked)
        self.setAccessibleDescription('已开启' if checked else '已关闭')
        self.setToolTip('已开启' if checked else '已关闭')

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Down, Qt.Key.Key_Home):
            self.setChecked(False);event.accept()
        elif event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_End):
            self.setChecked(True);event.accept()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle();event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():painter.setOpacity(.45)
        if self.hasFocus():
            painter.setPen(QPen(QColor('#8AABF5'), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 2, 54, 32), 16, 16)
        off, on = QColor('#C4CBD7'), QColor('#2460FF')
        t = self._position
        track = QColor(*(round(a + (b - a) * t) for a, b in zip(off.getRgb()[:3], on.getRgb()[:3])))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(3, 5, 50, 26), 13, 13)
        painter.setBrush(QColor('#FFFFFF'))
        painter.drawEllipse(QPointF(16 + 24 * t, 18), 10, 10)


class _ProcessingProfileEditor:

    def _build_editor(self, profiles, selected, *, recycle_available=False, video_processing_enabled=False, ui_font_size=13, embedded=False):
        from model_settings_ui import ModelSettingsPage

        self.profiles = copy.deepcopy(profiles) or [default_profile()]
        self.ui_font_size = 13
        self.setWindowTitle('设置')
        outer = QVBoxLayout(self)
        if embedded:
            self.setObjectName('ProcessorMain')
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            outer.setContentsMargins(24, 24, 24, 24)
            outer.setSpacing(18)
            outer.addWidget(page_header('设置', '管理实验方案、屏幕参数与采集偏好'))
            card = QWidget()
            card.setObjectName('ProcessorCard')
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(0, 0, 0, 0)
            card_layout.setSpacing(0)
            self._profile_card = card
            self._profile_scroll = QScrollArea()
            self._profile_scroll.setWidgetResizable(True)
            self._profile_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            canvas = QWidget()
            canvas_layout = QVBoxLayout(canvas);canvas_layout.setContentsMargins(0, 0, 0, 0);canvas_layout.setSpacing(0)
            canvas_layout.addWidget(card);canvas_layout.addStretch(1)
            self._profile_scroll.setWidget(canvas)
            canvas.setAutoFillBackground(False)
            self._profile_scroll.viewport().setAutoFillBackground(False)
            outer.addWidget(self._profile_scroll, 1)
        else:
            card_layout = outer
        tabs = QTabWidget()
        self.tabs = tabs
        tabs.setObjectName('ProfileSettingsTabs')
        tabs.setStyleSheet('QTabWidget#ProfileSettingsTabs::pane { border:0; } '
                          'QTabBar::tab { padding:18px 0; margin:0 15px; min-height:18px; }')
        card_layout.addWidget(tabs)
        experiment = QWidget()
        tabs.addTab(experiment, '实验设置')
        self.model_settings = ModelSettingsPage()
        tabs.addTab(self.model_settings, '模型设置')
        if recycle_available:
            recycle = QWidget()
            recycle_layout = QVBoxLayout(recycle)
            recycle_layout.setContentsMargins(24, 24, 24, 24)
            recycle_layout.setSpacing(18)
            recycle_layout.addWidget(label('回收站', 'ProcessorHeading'))
            recycle_layout.addWidget(label('移除的数据保留7天，可恢复，也可提前永久清理。', wrap=True))
            recycle_layout.addWidget(label('仅移除条目的记录，清理时不会删除原文件。', 'Muted', wrap=True))
            actions = QHBoxLayout()
            self.recycle_button = button('打开回收站', lambda: self.recycle_requested.emit(), primary=True)
            actions.addWidget(self.recycle_button)
            actions.addStretch()
            recycle_layout.addLayout(actions)
            recycle_layout.addStretch()
            tabs.addTab(recycle, '回收站')
        extras = QWidget()
        extras_layout = QVBoxLayout(extras)
        extras_layout.setContentsMargins(24, 24, 24, 24)
        extras_layout.setSpacing(18)
        extras_layout.addWidget(label('额外功能', 'ProcessorHeading'))
        feature_row = QHBoxLayout()
        feature_row.addWidget(label('视频处理'))
        feature_row.addStretch()
        self.video_processing_switch = ToggleSwitch(video_processing_enabled)
        self.video_processing_switch.setAccessibleName('启用视频处理功能')
        self.video_processing_switch.toggled.connect(self.video_processing_toggled)
        feature_row.addWidget(self.video_processing_switch)
        extras_layout.addLayout(feature_row)
        extras_layout.addWidget(label('开启后在导航栏显示视频处理入口。更改自动保存。', 'Muted', wrap=True))
        extras_layout.addWidget(divider())
        extras_layout.addWidget(label('界面字体大小', 'ProcessorHeading'))
        font_row = QHBoxLayout();font_row.setSpacing(16)
        slider_column = QVBoxLayout();slider_column.setSpacing(5)
        self.font_size_slider = QSlider(Qt.Orientation.Horizontal)
        self.font_size_slider.setRange(11, 18)
        self.font_size_slider.setSingleStep(1);self.font_size_slider.setPageStep(1)
        self.font_size_slider.setAccessibleName('界面字体大小滑动条')
        slider_column.addWidget(self.font_size_slider)
        limits=QHBoxLayout();limits.addWidget(label('11 px', 'Muted'));limits.addStretch();limits.addWidget(label('18 px', 'Muted'))
        slider_column.addLayout(limits)
        font_row.addLayout(slider_column, 1)
        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(11, 18);self.font_size_spin.setSuffix(' px')
        self.font_size_spin.setAccessibleName('界面字体大小像素值')
        self.font_size_spin.setMinimumWidth(110)
        self.font_size_spin.setMaximumWidth(140)
        _numeric_text_layout(self.font_size_spin)
        font_row.addWidget(self.font_size_spin)
        self.font_size_reset_button = button('恢复默认', lambda: self._font_size_edited(13))
        self.font_size_reset_button.setAccessibleName('恢复默认字体大小13px')
        font_row.addWidget(self.font_size_reset_button)
        extras_layout.addLayout(font_row)
        extras_layout.addWidget(label('调整整个界面的文字大小，更改立即生效并自动保存。', 'Muted', wrap=True))
        self.font_size_slider.valueChanged.connect(self._font_size_edited)
        self.font_size_spin.valueChanged.connect(self._font_size_edited)
        extras_layout.addStretch()
        tabs.addTab(extras, '额外功能')

        layout = QVBoxLayout(experiment)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        scheme = QWidget()
        scheme.setObjectName('ProfileSchemeStrip')
        scheme.setStyleSheet('QWidget#ProfileSchemeStrip { background:#F8FAFD; border-top:1px solid #DCE6F5; '
                            'border-bottom:1px solid #DCE6F5; }')
        scheme_layout = QVBoxLayout(scheme)
        scheme_layout.setContentsMargins(22, 16, 22, 18)
        scheme_layout.setSpacing(8)
        scheme_layout.addWidget(label('当前实验方案', 'Muted'))
        top = QHBoxLayout();top.setSpacing(10)
        self.choice = QComboBox()
        for profile in self.profiles:
            self.choice.addItem(profile['name'], profile['id'])
        self.choice.setCurrentIndex(max(0, self.choice.findData(selected)))
        top.addWidget(self.choice, 1)
        self.add_button = button('添加方案', self.add_profile)
        self.add_button.setIcon(icon('plus', color='#2460FF', size=16))
        top.addWidget(self.add_button)
        scheme_layout.addLayout(top)
        layout.addWidget(scheme)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        form = QVBoxLayout(body)
        form.setContentsMargins(22, 18, 22, 18)
        form.setSpacing(12)
        form.addWidget(section_header('基础信息', 'sliders'))
        basic = QGridLayout()
        basic.setContentsMargins(0, 0, 0, 0);basic.setHorizontalSpacing(14)
        basic.setColumnStretch(0, 1);basic.setColumnStretch(1, 1)
        self.name = QLineEdit()
        basic.addWidget(field_box('方案名称', self.name), 0, 0)
        self.stft_window = QDoubleSpinBox()
        self.stft_window.setRange(MIN_STFT_WINDOW_S, MAX_STFT_WINDOW_S)
        self.stft_window.setDecimals(2)
        self.stft_window.setSuffix(' 秒')
        self.stft_window.setAccessibleName('STFT 窗长')
        _numeric_text_layout(self.stft_window)
        basic.addWidget(field_box('STFT 窗长', self.stft_window), 0, 1)
        form.addLayout(basic)
        geometry_heading = QHBoxLayout()
        geometry_heading.addWidget(section_header('屏幕与相机', 'monitor'))
        geometry_heading.addStretch()
        self.use_recorded = QCheckBox('使用采集记录中的屏幕与相机参数')
        geometry_heading.addWidget(self.use_recorded)
        form.addLayout(geometry_heading)
        self.geometry_box = QWidget()
        geometry_form = QGridLayout(self.geometry_box)
        geometry_form.setContentsMargins(0, 0, 0, 0)
        geometry_form.setHorizontalSpacing(14);geometry_form.setVerticalSpacing(12)
        for column in range(3):geometry_form.setColumnStretch(column, 1)
        self.values = {}
        for key, title, minimum, maximum in (
                ('screen_width_cm', '屏幕宽度（cm）', 1, 300),
                ('screen_height_cm', '屏幕高度（cm）', 1, 300),
                ('camera_x_cm', '相机水平偏移（cm）', -100, 100),
                ('camera_gap_cm', '相机距屏幕上沿（cm）', -100, 100),
                ('view_distance_cm', '观看距离（cm）', 15, 200),
                ('fov_degrees', '相机水平视场角（°）', 20, 130)):
            field = QDoubleSpinBox()
            field.setRange(minimum, maximum)
            field.setDecimals(3 if key in ('screen_width_cm', 'screen_height_cm') else 2)
            _numeric_text_layout(field)
            self.values[key] = field
        for axis, title in (('width', '屏幕横向分辨率（px）'), ('height', '屏幕纵向分辨率（px）')):
            field = QSpinBox()
            field.setRange(100, 32768)
            _numeric_text_layout(field)
            self.values['screen_resolution_' + axis] = field
            field.valueChanged.connect(lambda _, key='screen_resolution_' + axis:
                                       self._resolution_edited.add(key))
        self.values['fov_degrees'].setToolTip('小米 Pad 8 前置水平视场角未公开。默认 60°是兼容估值，可编辑；记录内参优先。')
        self.values['camera_gap_cm'].setToolTip('默认 1 cm 为相机距屏幕上沿的估值，可按设备实测修改。')
        for key in ('screen_width_cm', 'screen_height_cm'):
            self.values[key].setToolTip('默认尺寸由 11.2 英寸对角线和 3200:2136 比例推算，可按实测修改。')
        self.top_center = QCheckBox('相机位于屏幕正上方中央')
        geometry_form.addWidget(self.top_center, 1, 0, 1, 3)
        self.distance = QComboBox()
        self.distance.addItem('逐帧估计距离', 'estimated')
        self.distance.addItem('固定距离', 'fixed')
        for row, columns in (
            (0, (('screen_width_cm', '屏幕宽度（cm）'), ('screen_height_cm', '屏幕高度（cm）'), ('view_distance_cm', '观看距离（cm）'))),
            (2, (('camera_x_cm', '相机水平偏移（cm）'), ('camera_gap_cm', '相机距屏幕上沿（cm）'), ('fov_degrees', '相机水平视场角（°）'))),
            (3, (('screen_resolution_width', '屏幕横向分辨率（px）'), ('screen_resolution_height', '屏幕纵向分辨率（px）'))),
        ):
            for column, (key, caption) in enumerate(columns):
                geometry_form.addWidget(field_box(caption, self.values[key]), row, column)
        geometry_form.addWidget(field_box('距离方式', self.distance), 3, 2)
        form.addWidget(self.geometry_box)
        self.camera_status = QLabel()
        self.camera_status.setObjectName('Muted')
        self.camera_status.setWordWrap(True)
        self.camera_status.setAccessibleName('相机标定状态')
        form.addWidget(self.camera_status)
        form.addStretch(1)
        scroll.setWidget(body)
        body.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(scroll, 1)
        footer = QWidget()
        footer.setObjectName('ProfileSaveStrip')
        footer.setStyleSheet('QWidget#ProfileSaveStrip { background:#F8FAFD; border-top:1px solid #DCE6F5; '
                            'border-bottom-left-radius:14px; border-bottom-right-radius:14px; }')
        actions = QHBoxLayout(footer)
        actions.setContentsMargins(22, 16, 22, 16);actions.setSpacing(10)
        self.status = label('', 'Muted', wrap=True)
        actions.addWidget(self.status)
        actions.addStretch()
        self.cancel_button = button('取消', self.cancel)
        self.save_button = button('保存', self.save, primary=True)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.save_button)
        layout.addWidget(footer)
        self.current = self.choice.currentIndex()
        self._resolution_edited = set()
        self.choice.currentIndexChanged.connect(self.switch_profile)
        self.use_recorded.toggled.connect(lambda checked: self.geometry_box.setEnabled(not checked))
        self.use_recorded.toggled.connect(self._sync_camera_status)
        self.top_center.toggled.connect(lambda checked: self.values['camera_x_cm'].setEnabled(not checked))
        self.distance.currentIndexChanged.connect(lambda: self.values['view_distance_cm'].setEnabled(self.distance.currentData() == 'fixed'))
        self.load_fields()
        self.selected = self.profiles[self.current]['id']
        self._saved_profiles = copy.deepcopy(self.profiles)
        self._saved_selected = self.selected
        self.set_ui_font_size(ui_font_size)

    @staticmethod
    def _font_size_value(value):
        return min(18, max(11, value)) if isinstance(value, int) and not isinstance(value, bool) else 13

    def set_ui_font_size(self, value):
        """Synchronize a persisted UI preference without emitting another change."""
        self.ui_font_size = self._font_size_value(value)
        for control in (self.font_size_slider, self.font_size_spin):
            blocked = control.blockSignals(True)
            control.setValue(self.ui_font_size)
            control.blockSignals(blocked)
        self._resize_profile_card()

    def _font_size_edited(self, value):
        value = self._font_size_value(value)
        if value == self.ui_font_size:return
        self.set_ui_font_size(value)
        self.ui_font_size_changed.emit(value)

    def _resize_profile_card(self):
        if not hasattr(self, '_profile_card'):return
        ratio = self.ui_font_size / 13
        desired = round(734 * (1 + max(0, ratio - 1) * .65))
        # The inner editor scrolls within the card. Very short windows can also
        # scroll the card, so its save controls remain reachable at large fonts.
        available = max(1, self.height() - self.layout().contentsMargins().top()
                        - self.layout().contentsMargins().bottom()
                        - self.layout().itemAt(0).widget().sizeHint().height() - self.layout().spacing())
        minimum = round(450 * max(1, ratio))
        self._profile_card.setFixedHeight(min(desired, max(minimum, available)))

    def reload(self, profiles, selected, video_processing_enabled=False):
        """Refresh profile fields in place; preserve tabs and the model settings widget."""
        self.profiles = copy.deepcopy(profiles) or [default_profile()]
        self.choice.blockSignals(True)
        self.choice.clear()
        for profile in self.profiles:
            self.choice.addItem(profile['name'], profile['id'])
        self.current = max(0, self.choice.findData(selected))
        self.choice.setCurrentIndex(self.current)
        self.choice.blockSignals(False)
        self.selected = self.profiles[self.current]['id']
        self._saved_profiles = copy.deepcopy(self.profiles)
        self._saved_selected = self.selected
        self.video_processing_switch.set_checked_immediately(video_processing_enabled)
        self.load_fields()
        self.status.clear()

    def read_fields(self):
        profile = copy.deepcopy(self.profiles[self.current])
        profile['name'] = self.name.text().strip()
        profile['stft_window_s'] = self.stft_window.value()
        profile['use_recorded_geometry'] = self.use_recorded.isChecked()
        geometry = profile['geometry']
        geometry.update({key: value.value() for key, value in self.values.items()
                         if not key.startswith('screen_resolution_')
                         or key in geometry or key in self._resolution_edited})
        geometry['camera_top_center'] = self.top_center.isChecked()
        geometry['distance_mode'] = self.distance.currentData()
        return validate_profile(profile)

    def load_fields(self):
        profile = self.profiles[self.current]
        self.name.setText(profile['name'])
        self.stft_window.setValue(profile.get('stft_window_s', DEFAULT_STFT_WINDOW_S))
        self.use_recorded.setChecked(profile['use_recorded_geometry'])
        self.geometry_box.setEnabled(not self.use_recorded.isChecked())
        for key, value in self.values.items():
            value.blockSignals(True)
            value.setValue(profile['geometry'].get(key, default_profile()['geometry'][key]))
            value.blockSignals(False)
        self._resolution_edited.clear()
        self.top_center.setChecked(profile['geometry']['camera_top_center'])
        self.values['camera_x_cm'].setEnabled(not self.top_center.isChecked())
        self.distance.setCurrentIndex(self.distance.findData(profile['geometry']['distance_mode']))
        self.values['view_distance_cm'].setEnabled(self.distance.currentData() == 'fixed')
        self._sync_camera_status()

    def _sync_camera_status(self, *_):
        profile = copy.deepcopy(self.profiles[self.current])
        profile['use_recorded_geometry'] = self.use_recorded.isChecked()
        self.camera_status.setText(camera_geometry_status(profile))

    def switch_profile(self, index):
        try:
            self.profiles[self.current] = self.read_fields()
        except ValueError as error:
            self.choice.blockSignals(True)
            self.choice.setCurrentIndex(self.current)
            self.choice.blockSignals(False)
            QMessageBox.warning(self, '检查参数', str(error))
            return
        self.current = index
        self.load_fields()

    def add_profile(self):
        try:
            self.profiles[self.current] = self.read_fields()
        except ValueError as error:
            QMessageBox.warning(self, '检查参数', str(error))
            return
        profile = default_profile()
        profile.update(id=uuid.uuid4().hex, name=f'实验方案 {len(self.profiles) + 1}', use_recorded_geometry=False)
        self.profiles.append(profile)
        self.choice.addItem(profile['name'], profile['id'])
        self.choice.setCurrentIndex(len(self.profiles) - 1)

    def save(self):
        try:
            self.profiles[self.current] = self.read_fields()
            self.selected = self.profiles[self.current]['id']
        except ValueError as error:
            QMessageBox.warning(self, '检查参数', str(error))
            return
        self._save_complete()


class ProcessingProfilePage(_ProcessingProfileEditor, QWidget):
    profiles_saved = pyqtSignal(object, str)
    video_processing_toggled = pyqtSignal(bool)
    ui_font_size_changed = pyqtSignal(int)
    recycle_requested = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self, profiles, selected, parent=None, *, recycle_available=False, video_processing_enabled=False, ui_font_size=13):
        super().__init__(parent)
        self._build_editor(profiles, selected, recycle_available=recycle_available,
                           video_processing_enabled=video_processing_enabled, ui_font_size=ui_font_size, embedded=True)

    def _save_complete(self):
        # The owner persists first and calls reload on success; failures keep the draft.
        self.profiles_saved.emit(copy.deepcopy(self.profiles), self.selected)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_profile_card()

    def cancel(self):
        self.reload(self._saved_profiles, self._saved_selected, self.video_processing_switch.isChecked())
        self.cancelled.emit()


class ProcessingProfileDialog(_ProcessingProfileEditor, QDialog):
    recycle_requested = pyqtSignal()
    video_processing_toggled = pyqtSignal(bool)
    ui_font_size_changed = pyqtSignal(int)

    def __init__(self, profiles, selected, parent=None, *, recycle_available=False, video_processing_enabled=False, ui_font_size=13):
        super().__init__(parent)
        self.resize(600, 575)
        self._build_editor(profiles, selected, recycle_available=recycle_available,
                           video_processing_enabled=video_processing_enabled, ui_font_size=ui_font_size)

    def _save_complete(self):
        self.accept()

    def cancel(self):
        self.reject()
