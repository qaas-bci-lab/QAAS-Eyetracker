"""Automatic camera selection and storage settings for model-free acquisition."""
from __future__ import annotations

import copy
import math
from pathlib import Path
from tempfile import TemporaryFile

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QKeySequence, QPixmap
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QDoubleSpinBox,
                             QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QProgressBar, QPushButton,
                             QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from app_paths import DATA_ROOT
from scheme_store import normalize_settings, processing_for_mode, save_settings, validate_processing
from capture_settings_style import apply_capture_settings_style, choose_capture_path
from settings_layout import settings_group, settings_navigation, fit_settings_window
from start_trigger import normalize_start_trigger
from window_chrome import install_chrome


class CameraDevicesWorker(QThread):
    devices_ready = pyqtSignal(list)
    failed = pyqtSignal(str)

    def run(self):
        try:
            from native_camera import camera_devices
            self.devices_ready.emit(camera_devices())
        except Exception as error:
            self.failed.emit(str(error))


class CameraPreviewWorker(QThread):
    frame_ready = pyqtSignal(object)
    format_ready = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config

    def run(self):
        camera = None
        try:
            import cv2
            from capture import open_working_camera
            camera, frame = open_working_camera(self.config, cancelled=self.isInterruptionRequested)
            negotiated = getattr(camera, 'negotiated_format', None)
            if negotiated and not self.isInterruptionRequested():
                self.format_ready.emit(dict(negotiated))
            misses = 0
            while not self.isInterruptionRequested():
                if frame is not None:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                                   QImage.Format.Format_RGB888).copy()
                    self.frame_ready.emit(image)
                ok, frame = camera.read()
                if not ok:
                    frame = None
                    misses += 1
                    if misses >= 3:
                        raise RuntimeError('无法读取画面，请检查摄像头连接和权限')
                else:
                    misses = 0
        except Exception as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))
        finally:
            if camera is not None:
                try:
                    camera.release()
                except Exception as error:
                    if not self.isInterruptionRequested():
                        self.failed.emit(str(error))


class RawSettingsDialog(QDialog):
    camera_configuration_saved = pyqtSignal(dict)

    RESOLUTION_PRESETS = ((1920, 1080), (2560, 1440), (2736, 1824),
                          (3840, 2160), (1680, 1050), (1920, 1200))

    def __init__(self, data, parent=None, **_):
        super().__init__(parent)
        self.data = normalize_settings(data)
        self.setWindowTitle('设置')
        self.setObjectName('EyeSettings')
        self.resize(680, 520)
        self.setMinimumSize(560, 430)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self._scan_started = False
        self._preview_worker = None
        self._closing_result = None
        self._preview_available = False
        self._preview_format = {}
        self._applying_screen_preset = False
        self.devices = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 12)
        layout.setSpacing(10)
        install_chrome(self, layout)
        self.settings_pages = QTabWidget()
        self.settings_pages.tabBar().hide()
        self.settings_pages.setStyleSheet('QTabWidget::pane { border:0; }')

        def add_page(title, group):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            body = QWidget()
            body.setObjectName('SettingsPage')
            sections = QVBoxLayout(body)
            sections.setContentsMargins(0, 0, 4, 0)
            sections.setSpacing(10)
            sections.addWidget(group)
            sections.addStretch()
            scroll.setWidget(body)
            self.settings_pages.addTab(scroll, title)

        camera_group, form = settings_group('相机')
        self.camera_status = QLabel('检测中')
        self.camera_status.setWordWrap(True)
        form.addRow(self.camera_status)
        self.camera_progress = QProgressBar()
        self.camera_progress.setRange(0, 0)
        self.camera_progress.setTextVisible(False)
        self.camera_progress.setFixedHeight(6)
        form.addRow(self.camera_progress)
        self.camera_controls = QWidget()
        controls = QVBoxLayout(self.camera_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.camera = QComboBox()
        self.camera.setAccessibleName('摄像头')
        self.camera.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.camera.setMinimumContentsLength(12)
        self.fps = QComboBox()
        self.fps.setAccessibleName('采集帧率')
        row.addWidget(self.camera, 1)
        row.addWidget(self.fps)
        controls.addLayout(row)
        self.preview = QLabel('等待画面')
        self.preview.setMinimumHeight(180)
        self.preview.setMaximumHeight(220)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        controls.addWidget(self.preview)
        self.apply_camera = QPushButton('应用')
        self.apply_camera.setAccessibleName('应用相机')
        self.apply_camera.setEnabled(False)
        self.apply_camera.clicked.connect(self.apply_camera_selection)
        controls.addWidget(self.apply_camera)
        self.camera_controls.setEnabled(False)
        form.addRow(self.camera_controls)
        add_page('相机', camera_group)
        screen_group, screen_form = settings_group('屏幕参数')
        geometry = self.data['geometry']
        screen = parent.screen() if parent is not None else QApplication.primaryScreen()
        size = screen.geometry()
        scale = float(screen.devicePixelRatio())
        self.detected_resolution = (round(size.width() * scale), round(size.height() * scale))
        self._resolution_source = geometry.get('screen_resolution_source',
            'saved' if 'screen_resolution_width' in geometry else 'detected')
        self._physical_size_source = geometry.get('screen_physical_size_source', 'saved')
        self.screen_width_mm = QDoubleSpinBox()
        self.screen_height_mm = QDoubleSpinBox()
        for control, key, title in (
                (self.screen_width_mm, 'screen_width_cm', '屏幕宽度'),
                (self.screen_height_mm, 'screen_height_cm', '屏幕高度')):
            control.setRange(30, 3000)
            control.setDecimals(2)
            control.setSuffix(' mm')
            control.setAccessibleName(title)
            control.setValue(float(geometry[key]) * 10)
            screen_form.addRow(title, control)
        self.resolution_presets = QComboBox()
        self.resolution_presets.setAccessibleName('常用分辨率')
        self.resolution_presets.addItem('自定义', None)
        detected_width, detected_height = self.detected_resolution
        self.resolution_presets.addItem(
            f'当前屏幕  {detected_width} × {detected_height}', self.detected_resolution)
        for preset in self.RESOLUTION_PRESETS:
            self.resolution_presets.addItem(f'{preset[0]} × {preset[1]}', preset)
        screen_form.addRow('常用分辨率', self.resolution_presets)
        resolution_row = QHBoxLayout()
        resolution_row.setSpacing(8)
        self.screen_width_px = QSpinBox()
        self.screen_height_px = QSpinBox()
        for control, key, detected, title in (
                (self.screen_width_px, 'screen_resolution_width', self.detected_resolution[0], '分辨率宽'),
                (self.screen_height_px, 'screen_resolution_height', self.detected_resolution[1], '分辨率高')):
            control.setRange(100, 32768)
            control.setSuffix(' px')
            control.setAccessibleName(title)
            control.setValue(int(geometry.get(key, detected)))
        resolution_row.addWidget(self.screen_width_px, 1)
        resolution_row.addWidget(QLabel('×'))
        resolution_row.addWidget(self.screen_height_px, 1)
        screen_form.addRow('分辨率', resolution_row)
        self.calibration_size = QLabel()
        self.calibration_size.setWordWrap(True)
        screen_form.addRow('校准范围', self.calibration_size)
        self.resolution_status = QLabel()
        self.resolution_status.setWordWrap(True)
        screen_form.addRow(self.resolution_status)
        resolution = (self.screen_width_px.value(), self.screen_height_px.value())
        preset_index = next((index for index in range(1, self.resolution_presets.count())
                             if tuple(self.resolution_presets.itemData(index)) == resolution), 0)
        self.resolution_presets.setCurrentIndex(preset_index)
        for control in (self.screen_width_mm, self.screen_height_mm):
            control.valueChanged.connect(self.physical_size_changed)
        for control in (self.screen_width_px, self.screen_height_px):
            control.valueChanged.connect(self.resolution_changed)
        self.resolution_presets.currentIndexChanged.connect(self.apply_resolution_preset)
        self.refresh_screen_size()
        add_page('屏幕参数', screen_group)
        storage, storage_form = settings_group('保存位置')
        directory = (processing_for_mode(self.data, 'experiment') or {}).get('output_dir')
        self.processing_output_dir = QLineEdit(directory or str(DATA_ROOT / 'sessions'))
        self.processing_output_dir.setAccessibleName('实验保存位置')
        storage_row = QHBoxLayout()
        storage_row.addWidget(self.processing_output_dir, 1)
        choose = QPushButton('选择文件夹')
        choose.clicked.connect(self.choose_directory)
        storage_row.addWidget(choose)
        storage_form.addRow(storage_row)
        add_page('保存位置', storage)

        trigger_group, trigger_form = settings_group('开始方式')
        trigger = normalize_start_trigger(self.data.get('start_trigger'))
        self.start_trigger_kind = QComboBox()
        self.start_trigger_kind.setAccessibleName('实验和测试的开始方式')
        self.start_trigger_kind.setToolTip('此设置同时用于实验和测试的正式开始操作。')
        for title, kind in (('鼠标右键', 'right_click'), ('鼠标左键', 'left_click'),
                            ('指定按键', 'key'), ('任意键', 'any_key')):
            self.start_trigger_kind.addItem(title, kind)
        self.start_trigger_kind.setCurrentIndex(self.start_trigger_kind.findData(trigger['kind']))
        trigger_form.addRow('触发方式', self.start_trigger_kind)
        self.start_trigger_key = QKeySequenceEdit(
            QKeySequence.fromString(trigger['key'], QKeySequence.SequenceFormat.PortableText))
        self.start_trigger_key.setAccessibleName('实验和测试的开始按键')
        self.start_trigger_key.setMaximumSequenceLength(1)
        trigger_form.addRow('开始按键', self.start_trigger_key)
        trigger_note = QLabel('此设置适用于注视开始和休息后的校准。Esc 用于结束实验。')
        trigger_note.setWordWrap(True)
        trigger_form.addRow(trigger_note)

        def update_key_visibility():
            trigger_form.setRowVisible(self.start_trigger_key, self.start_trigger_kind.currentData() == 'key')

        self.start_trigger_kind.currentIndexChanged.connect(update_key_visibility)
        update_key_visibility()
        add_page('开始方式', trigger_group)

        navigation, self.settings_nav_buttons = settings_navigation(self.settings_pages)
        content = QHBoxLayout()
        content.setSpacing(12)
        content.addWidget(navigation)
        content.addWidget(self.settings_pages, 1)
        layout.addLayout(content, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        save = QPushButton('保存')
        save.setProperty('primary', True)
        save.clicked.connect(self.save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self.camera.currentIndexChanged.connect(self.select_camera)
        self.fps.currentIndexChanged.connect(self.restart_preview)
        apply_capture_settings_style(self)

    def showEvent(self, event):
        super().showEvent(event)
        fit_settings_window(self)
        if not self._scan_started:
            self._scan_started = True
            QTimer.singleShot(0, self.start_scan)

    def start_scan(self):
        if self._closing_result is not None or (getattr(self, 'scan_worker', None)
                                               and self.scan_worker.isRunning()):
            return
        self.camera_status.setText('检测中')
        self.camera_progress.show()
        self.camera_controls.setEnabled(False)
        self.scan_worker = CameraDevicesWorker(self)
        self.scan_worker.devices_ready.connect(self.devices_found)
        self.scan_worker.failed.connect(self.show_camera_error)
        self.scan_worker.finished.connect(self.finish_closing)
        self.scan_worker.start()

    def devices_found(self, devices):
        if self._closing_result is not None:
            return
        self.devices = devices
        self.camera.blockSignals(True)
        self.camera.clear()
        for device in devices:
            self.camera.addItem(device['name'], device['id'])
        geometry = self.data['geometry']
        saved_id = geometry.get('camera_device_id')
        if saved_id:
            selected = self.camera.findData(saved_id)
        else:
            selected = next((i for i, device in enumerate(devices)
                             if device['index'] == geometry.get('camera_index', 0)), -1)
        self.camera.setCurrentIndex(max(0, selected) if devices else -1)
        self.camera.blockSignals(False)
        self.camera_progress.hide()
        self.camera_controls.setEnabled(bool(devices))
        self.camera.setEnabled(len(devices) > 1)
        self.apply_camera.setVisible(len(devices) > 1)
        if devices:
            self.select_camera()
        else:
            self.show_camera_error('未找到摄像头，请连接设备后重新打开设置')

    def select_camera(self, *_):
        index = self.camera.currentIndex()
        if index < 0:
            return
        device = self.devices[index]
        requested = float(self.data['geometry'].get('camera_fps', 30))
        rates = {round(float(fmt['max_fps']), 3) for fmt in device.get('formats', [])
                 if float(fmt.get('max_fps', 0)) > 0}
        # Keep the requested output cadence available if camera throughput is lower.
        rates.add(30.)
        self.fps.blockSignals(True)
        self.fps.clear()
        for rate in sorted(rates):
            self.fps.addItem(f'{rate:g} Hz', rate)
        selected = self.fps.findData(requested)
        self.fps.setCurrentIndex(selected if selected >= 0 else self.fps.findData(30.))
        self.fps.blockSignals(False)
        self.restart_preview()

    def camera_config(self):
        device = self.devices[self.camera.currentIndex()]
        geometry = self.data['geometry']
        saved_id = geometry.get('camera_device_id')
        saved_device = (device['id'] == saved_id if saved_id else
                        device['index'] == geometry.get('camera_index', 0))
        return dict(camera_backend='qt', camera_device_id=device['id'], camera_name=device['name'],
                    camera_index=device['index'], camera_fps=float(self.fps.currentData() or 30),
                    camera_width=geometry.get('camera_width', 1280) if saved_device else 1280,
                    camera_height=geometry.get('camera_height', 720) if saved_device else 720)

    def camera_selection_is_saved(self, config):
        geometry = self.data['geometry']
        return (geometry.get('camera_device_id') == config['camera_device_id']
                and geometry.get('camera_fps', 30) == config['camera_fps']
                and geometry.get('camera_backend', 'qt') == config['camera_backend'])

    def restart_preview(self, *_):
        if self._closing_result is not None or self.camera.currentIndex() < 0:
            return
        self._preview_available = False
        self._preview_format = {}
        self.apply_camera.setEnabled(False)
        self.camera_status.setToolTip('')
        self.camera_status.setText(f"正在打开摄像头（{self.camera_config()['camera_fps']:g} Hz）")
        self.camera_progress.show()
        self.preview.clear()
        self.preview.setText('等待画面')
        if self._preview_worker is not None:
            self._preview_worker.requestInterruption()
            return
        self.start_preview()

    def start_preview(self):
        if self._closing_result is not None:
            self.finish_closing()
            return
        self._preview_worker = CameraPreviewWorker(self.camera_config(), self)
        self._preview_worker.frame_ready.connect(self.show_frame)
        self._preview_worker.format_ready.connect(self.show_preview_format)
        self._preview_worker.failed.connect(self.show_preview_error)
        self._preview_worker.finished.connect(self.preview_finished)
        self._preview_worker.start()

    def show_preview_format(self, negotiated):
        worker = self._preview_worker
        if worker is not None and self.sender() is worker and not worker.isInterruptionRequested():
            self._preview_format = negotiated
            width, height = negotiated.get('width'), negotiated.get('height')
            if width and height:
                self.camera_status.setToolTip(f"{width} × {height} · {negotiated.get('pixel_format') or '未知格式'}")

    def show_preview_error(self, message):
        worker = self._preview_worker
        if (worker is None or self.sender() is not worker or worker.isInterruptionRequested()
                or self._closing_result is not None):
            return
        hz = worker.config['camera_fps']
        self.show_camera_error(f'{hz:g} Hz 无法打开摄像头。可选择其他帧率重试。')
        self.camera_status.setToolTip(message)

    def show_frame(self, image):
        worker = self._preview_worker
        if (self._closing_result is not None or worker is None or worker.isInterruptionRequested()
                or (self.sender() is not None and self.sender() is not worker)):
            return
        self.preview.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        if not self._preview_available:
            self._preview_available = True
            self.camera_progress.hide()
            config = self.camera_config()
            width, height = self._preview_format.get('width'), self._preview_format.get('height')
            mode_text = f'（{width} × {height}）' if width and height else ''
            if self.camera_selection_is_saved(config):
                self.camera_status.setText('正在使用此相机' + mode_text)
            elif len(self.devices) == 1:
                self.save_camera_configuration(config)
            else:
                self.camera_status.setText('预览已就绪' + mode_text + '，点击应用后使用此配置')
                self.apply_camera.setEnabled(True)

    def preview_finished(self):
        worker = self._preview_worker
        restart = worker is not None and worker.isInterruptionRequested()
        self._preview_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._closing_result is not None:
            self.finish_closing()
        elif restart:
            self.start_preview()

    def show_camera_error(self, message):
        self._preview_available = False
        self.camera_progress.hide()
        self.camera_status.setText(message)
        self.apply_camera.setEnabled(False)

    def apply_camera_selection(self):
        if self._preview_available and self.apply_camera.isEnabled():
            self.save_camera_configuration(self.camera_config())

    def save_camera_configuration(self, config):
        values = copy.deepcopy(self.data)
        values['geometry'].update(config)
        try:
            self.data = save_settings(values)
        except (OSError, ValueError) as error:
            self.camera_status.setText(f'相机配置未保存：{error}')
            return
        self.apply_camera.setEnabled(False)
        self.camera_status.setText('相机配置已应用')
        self.camera_configuration_saved.emit(config)

    def choose_directory(self):
        directory = choose_capture_path(self, '选择实验保存位置', self.processing_output_dir.text())
        if directory:
            self.processing_output_dir.setText(directory)

    def screen_geometry(self):
        width, height = self.screen_width_px.value(), self.screen_height_px.value()
        width_mm, height_mm = self.screen_width_mm.value(), self.screen_height_mm.value()
        return dict(screen_diagonal_in=math.hypot(width_mm, height_mm) / 25.4,
                    screen_resolution_width=width, screen_resolution_height=height,
                    screen_width_cm=width_mm / 10, screen_height_cm=height_mm / 10,
                    screen_width_mm=width_mm, screen_height_mm=height_mm,
                    screen_resolution_source=self._resolution_source,
                    screen_physical_size_source=self._physical_size_source)

    def apply_resolution_preset(self, index):
        preset = self.resolution_presets.itemData(index)
        if preset is None:
            self._resolution_source = 'manual'
            return
        width_px, height_px = preset
        self._applying_screen_preset = True
        try:
            self.screen_width_px.setValue(width_px)
            self.screen_height_px.setValue(height_px)
        finally:
            self._applying_screen_preset = False
        self._resolution_source = 'detected' if index == 1 else 'preset'
        self.refresh_screen_size()

    def resolution_changed(self, *_):
        if self._applying_screen_preset:
            return
        self._resolution_source = 'manual'
        self.resolution_presets.setCurrentIndex(0)
        self.refresh_screen_size()

    def physical_size_changed(self, *_):
        self._physical_size_source = 'manual_mm'
        self.refresh_screen_size()

    def refresh_screen_size(self, *_):
        geometry = self.screen_geometry()
        width_mm, height_mm = geometry['screen_width_cm'] * 10, geometry['screen_height_cm'] * 10
        ppi_x = geometry['screen_resolution_width'] * 25.4 / width_mm
        ppi_y = geometry['screen_resolution_height'] * 25.4 / height_mm
        box_width = width_mm * 100 / geometry['screen_resolution_width']
        box_height = height_mm * 100 / geometry['screen_resolution_height']
        ppi = f'{ppi_x:.1f} PPI' if abs(ppi_x - ppi_y) < .1 else f'{ppi_x:.1f} × {ppi_y:.1f} PPI'
        self.calibration_size.setText(
            f'{ppi}\n100 × 100 px  约 {box_width:.2f} × {box_height:.2f} mm')
        configured = (geometry['screen_resolution_width'], geometry['screen_resolution_height'])
        different = configured != self.detected_resolution
        self.resolution_status.setVisible(different)
        width, height = self.detected_resolution
        self.resolution_status.setText(f'当前系统为 {width} × {height} px，请核对屏幕分辨率')


    def save(self):
        from PyQt6.QtWidgets import QMessageBox
        try:
            trigger = normalize_start_trigger({
                'kind': self.start_trigger_kind.currentData(),
                'key': self.start_trigger_key.keySequence().toString(QKeySequence.SequenceFormat.PortableText),
            })
            policy = validate_processing(dict(mode='deferred', retain_raw_rgb=True,
                                              output_dir=self.processing_output_dir.text().strip()))
            directory = Path(policy['output_dir'])
            directory.mkdir(parents=True, exist_ok=True)
            with TemporaryFile(dir=directory):
                pass
            values = copy.deepcopy(self.data)
            values['geometry'].update(self.screen_geometry())
            values['processing_by_mode'] = {'experiment': policy}
            values['start_trigger'] = trigger
            save_settings(values)
            self.data = values
            self.accept()
        except Exception as error:
            QMessageBox.warning(self, '设置未保存', str(error))

    def done(self, result):
        self._closing_result = result
        if self._preview_worker is not None:
            self._preview_worker.requestInterruption()
        self.finish_closing()

    def finish_closing(self):
        if self._closing_result is None:
            return
        workers = (getattr(self, 'scan_worker', None), self._preview_worker)
        if any(worker is not None and worker.isRunning() for worker in workers):
            return
        super().done(self._closing_result)

    def closeEvent(self, event):
        event.ignore()
        self.reject()
