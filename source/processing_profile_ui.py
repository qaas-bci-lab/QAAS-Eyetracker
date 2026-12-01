"""Compact editing of named screen and camera geometry for offline processing."""
import copy
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QLabel, QSpinBox,
                             QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
                             QScrollArea, QTabWidget, QVBoxLayout, QWidget)

from processing_profiles import DEFAULT_STFT_WINDOW_S, MAX_STFT_WINDOW_S, MIN_STFT_WINDOW_S, camera_geometry_status, default_profile, validate_profile
from ui_components import button


class ProcessingProfileDialog(QDialog):
    def __init__(self, profiles, selected, parent=None):
        super().__init__(parent)
        from model_settings_ui import ModelSettingsPage

        self.profiles = copy.deepcopy(profiles)
        self.setWindowTitle('设置')
        self.resize(600, 575)
        outer = QVBoxLayout(self)
        tabs = QTabWidget()
        outer.addWidget(tabs)
        experiment = QWidget()
        tabs.addTab(experiment, '实验设置')
        self.model_settings = ModelSettingsPage()
        tabs.addTab(self.model_settings, '模型设置')

        layout = QVBoxLayout(experiment)
        top = QHBoxLayout()
        self.choice = QComboBox()
        for profile in self.profiles:
            self.choice.addItem(profile['name'], profile['id'])
        self.choice.setCurrentIndex(max(0, self.choice.findData(selected)))
        top.addWidget(self.choice, 1)
        top.addWidget(button('添加', self.add_profile))
        layout.addLayout(top)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        form = QFormLayout(body)
        self.name = QLineEdit()
        form.addRow('方案名称', self.name)
        self.stft_window = QDoubleSpinBox()
        self.stft_window.setRange(MIN_STFT_WINDOW_S, MAX_STFT_WINDOW_S)
        self.stft_window.setDecimals(2)
        self.stft_window.setSuffix(' 秒')
        self.stft_window.setAccessibleName('STFT 窗长')
        form.addRow('STFT 窗长', self.stft_window)
        self.use_recorded = QCheckBox('使用采集记录中的屏幕与相机参数')
        form.addRow(self.use_recorded)
        self.geometry_box = QWidget()
        geometry_form = QFormLayout(self.geometry_box)
        geometry_form.setContentsMargins(0, 0, 0, 0)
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
            self.values[key] = field
            geometry_form.addRow(title, field)
        for axis, title in (('width', '屏幕横向分辨率（px）'), ('height', '屏幕纵向分辨率（px）')):
            field = QSpinBox()
            field.setRange(100, 32768)
            self.values['screen_resolution_' + axis] = field
            field.valueChanged.connect(lambda _, key='screen_resolution_' + axis:
                                       self._resolution_edited.add(key))
            geometry_form.addRow(title, field)
        self.values['fov_degrees'].setToolTip('小米 Pad 8 前置水平视场角未公开。默认 60°是兼容估值，可编辑；记录内参优先。')
        self.values['camera_gap_cm'].setToolTip('默认 1 cm 为相机距屏幕上沿的估值，可按设备实测修改。')
        for key in ('screen_width_cm', 'screen_height_cm'):
            self.values[key].setToolTip('默认尺寸由 11.2 英寸对角线和 3200:2136 比例推算，可按实测修改。')
        self.top_center = QCheckBox('相机位于屏幕正上方中央')
        geometry_form.insertRow(2, self.top_center)
        self.distance = QComboBox()
        self.distance.addItem('逐帧估计距离', 'estimated')
        self.distance.addItem('固定距离', 'fixed')
        geometry_form.addRow('距离方式', self.distance)
        form.addRow(self.geometry_box)
        self.camera_status = QLabel()
        self.camera_status.setWordWrap(True)
        self.camera_status.setAccessibleName('相机标定状态')
        form.addRow(self.camera_status)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('取消', self.reject))
        actions.addWidget(button('保存', self.save, primary=True))
        layout.addLayout(actions)
        self.current = self.choice.currentIndex()
        self._resolution_edited = set()
        self.choice.currentIndexChanged.connect(self.switch_profile)
        self.use_recorded.toggled.connect(lambda checked: self.geometry_box.setEnabled(not checked))
        self.use_recorded.toggled.connect(self._sync_camera_status)
        self.top_center.toggled.connect(lambda checked: self.values['camera_x_cm'].setEnabled(not checked))
        self.distance.currentIndexChanged.connect(lambda: self.values['view_distance_cm'].setEnabled(self.distance.currentData() == 'fixed'))
        self.load_fields()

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
        self.accept()
