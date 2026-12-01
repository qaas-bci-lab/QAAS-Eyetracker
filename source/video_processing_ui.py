"""Standalone video processing page for the experiment processor."""

from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                             QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
                             QProgressBar, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from model_runtime import DEFAULT_PROCESSING_MODEL_ID, model_choices
from processing_control import ProcessingControl
from processing_profiles import DEFAULT_VIDEO_RESOLUTION, camera_geometry_status, default_profile
from processor_art import processor_icon
from ui_components import button, label


class VideoProcessingWorker(QThread):
    progress = pyqtSignal(int, int)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, source, destination, profile, processing_options, parent):
        super().__init__(parent)
        self.source = source
        self.destination = destination
        self.profile = profile
        self.processing_options = processing_options
        self.control = ProcessingControl()

    def run(self):
        try:
            from video_processing import process_video

            result = process_video(self.source, self.destination, profile=self.profile,
                                   on_progress=self.progress.emit,
                                   should_stop=self.control.should_stop,
                                   **self.processing_options)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)
        else:
            self.completed.emit(result)


class VideoProcessingPage(QWidget):
    """Read a single face video and save the estimated gaze points as TXT."""

    busy_changed = pyqtSignal(bool)
    VIDEO_FILTER = ('视频文件 (*.mp4 *.mov *.m4v *.avi *.mkv *.wmv *.webm '
                    '*.mpg *.mpeg *.mts *.m2ts);;所有文件 (*)')

    def __init__(self, processing_options, parent=None):
        super().__init__(parent)
        self.processing_options = processing_options
        self._worker = None
        self._result = None
        self.setAcceptDrops(True)
        self.setObjectName('ProcessorMain')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName('ProcessorMain')
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        content = QVBoxLayout(body)
        content.setContentsMargins(24, 22, 24, 24)
        content.setSpacing(14)
        content.addWidget(label('视频处理', 'ProcessorTitle'))

        files, file_fields = self._card('视频与输出')
        self.source_path = QLineEdit()
        self.source_path.setReadOnly(True)
        self.source_path.setAcceptDrops(False)
        self.source_path.setPlaceholderText('选择或拖入一个前置摄像头视频')
        self.output_path = QLineEdit()
        self.output_path.setReadOnly(True)
        self.output_path.setAcceptDrops(False)
        self.output_path.setPlaceholderText('默认保存到视频所在文件夹')
        file_fields.addLayout(self._file_row(
            self.source_path, '选择视频', 'folder', self.choose_video, '视频文件'))
        file_fields.addLayout(self._file_row(
            self.output_path, '另存为', 'file', self.choose_output, '输出 TXT 路径'))
        content.addWidget(files)

        self.geometry_card, geometry = self._card('分析设置')
        settings = QFormLayout()
        settings.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        settings.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        settings.setSpacing(10)
        geometry.addLayout(settings)
        self.models = QComboBox()
        self.models.setAccessibleName('视频处理模型')
        self.refresh_models()
        settings.addRow('模型', self.models)
        self.geometry_fields = {}
        for key, title in (('screen_width_cm', '屏幕宽度'), ('screen_height_cm', '屏幕高度')):
            settings.addRow(title, self._geometry_field(key, 1, 300, ' cm'))
        geometry.addWidget(label('以屏幕中心为坐标原点，单位为厘米。视频使用未校准的注视估计。',
                                 'Muted', wrap=True))

        self.advanced_toggle = self._button('高级参数', 'settings', self._toggle_advanced)
        self.advanced_toggle.setObjectName('ProcessorAdvancedToggle')
        self.advanced_toggle.setCheckable(True)
        settings_actions = QHBoxLayout()
        settings_actions.addWidget(self.advanced_toggle)
        settings_actions.addStretch(1)
        settings_actions.addWidget(button('恢复默认', self._reset_geometry, quiet=True))
        geometry.addLayout(settings_actions)

        self.advanced_panel = QWidget()
        advanced = QFormLayout(self.advanced_panel)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        advanced.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        advanced.setSpacing(10)
        for axis, title in (('width', '屏幕分辨率宽度'), ('height', '屏幕分辨率高度')):
            field = QSpinBox()
            field.setRange(100, 32768)
            field.setSuffix(' px')
            field.setKeyboardTracking(False)
            self.geometry_fields[f'screen_resolution_{axis}'] = field
            advanced.addRow(title, field)
        self.camera_centered = QCheckBox('相机位于屏幕正上方中央')
        self.camera_centered.toggled.connect(self._sync_geometry_controls)
        advanced.addRow(self.camera_centered)
        advanced.addRow('相机水平偏移', self._geometry_field('camera_x_cm', -100, 100, ' cm'))
        advanced.addRow('相机距屏幕上沿', self._geometry_field('camera_gap_cm', -100, 100, ' cm'))
        advanced.addRow('相机水平视场角', self._geometry_field('fov_degrees', 20, 130, '°'))
        self.geometry_fields['fov_degrees'].setToolTip('小米 Pad 8 前置水平视场角未公开。默认 60°为可编辑兼容估值。')
        self.geometry_fields['camera_gap_cm'].setToolTip('默认 1 cm 为相机距屏幕上沿的估值，可按设备实测修改。')
        self.camera_status = label(camera_geometry_status(default_profile() | {'use_recorded_geometry': False}), wrap=True)
        self.camera_status.setAccessibleName('相机标定状态')
        advanced.addRow(self.camera_status)
        self.distance_mode = QComboBox()
        self.distance_mode.addItem('逐帧估计距离', 'estimated')
        self.distance_mode.addItem('固定距离', 'fixed')
        self.distance_mode.currentIndexChanged.connect(self._sync_geometry_controls)
        advanced.addRow('距离方式', self.distance_mode)
        advanced.addRow('观看距离', self._geometry_field('view_distance_cm', 15, 200, ' cm'))
        self.advanced_panel.hide()
        geometry.addWidget(self.advanced_panel)
        self._reset_geometry()
        content.addWidget(self.geometry_card)

        run, run_fields = self._card('处理结果')
        self.status = label('选择视频后开始处理', 'Muted', wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        run_fields.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        run_fields.addWidget(self.progress)
        actions = QHBoxLayout()
        self.open_result = self._button('打开数据 TXT', 'file', self._open_result)
        self.open_result.setEnabled(False)
        self.start_button = self._button('开始处理', 'play', self.start_processing, primary=True)
        self.start_button.setObjectName('ProcessorStartAction')
        self.start_button.setEnabled(False)
        self.pause_button = button('暂停', self.toggle_pause)
        self.pause_button.hide()
        self.stop_button = button('取消处理', self.request_stop)
        self.stop_button.hide()
        actions.addWidget(self.open_result)
        actions.addStretch(1)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.start_button)
        run_fields.addLayout(actions)
        content.addWidget(run)
        content.addStretch(1)
        self.files_card = files
        scroll.setWidget(body)
        layout.addWidget(scroll)

    def refresh_models(self):
        previous = self.models.currentData() or DEFAULT_PROCESSING_MODEL_ID
        blocked = self.models.blockSignals(True)
        self.models.clear()
        for model_id, name in model_choices():
            self.models.addItem(name, model_id)
        index = self.models.findData(previous)
        self.models.setCurrentIndex(index if index >= 0 else self.models.findData(DEFAULT_PROCESSING_MODEL_ID))
        self.models.blockSignals(blocked)

    @staticmethod
    def _card(title):
        card = QWidget()
        card.setObjectName('ProcessorCard')
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        fields = QVBoxLayout(card)
        fields.setContentsMargins(18, 14, 18, 14)
        fields.setSpacing(10)
        fields.addWidget(label(title, 'ProcessorHeading'))
        return card, fields

    @staticmethod
    def _button(title, symbol, callback, *, primary=False):
        action = button(title, callback, primary=primary)
        action.setIcon(processor_icon(symbol, color='#FFFFFF' if primary else '#245BFF'))
        action.setIconSize(QSize(17, 17))
        return action

    def _file_row(self, field, title, symbol, callback, accessible_name):
        field.setAccessibleName(accessible_name)
        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(self._button(title, symbol, callback))
        return row

    def _geometry_field(self, key, minimum, maximum, suffix):
        field = QDoubleSpinBox()
        field.setDecimals(3 if key in ('screen_width_cm', 'screen_height_cm') else 2)
        field.setRange(minimum, maximum)
        field.setSuffix(suffix)
        field.setKeyboardTracking(False)
        self.geometry_fields[key] = field
        return field

    def _toggle_advanced(self):
        expanded = self.advanced_toggle.isChecked()
        self.advanced_panel.setVisible(expanded)
        self.advanced_toggle.setText('收起高级参数' if expanded else '高级参数')

    def _sync_geometry_controls(self):
        self.geometry_fields['camera_x_cm'].setEnabled(not self.camera_centered.isChecked())
        self.geometry_fields['view_distance_cm'].setEnabled(self.distance_mode.currentData() == 'fixed')

    def _reset_geometry(self):
        geometry = default_profile()['geometry']
        width, height = DEFAULT_VIDEO_RESOLUTION
        geometry.update(screen_resolution_width=width, screen_resolution_height=height)
        for key, field in self.geometry_fields.items():
            field.setValue(geometry[key])
        self.camera_centered.setChecked(geometry['camera_top_center'])
        self.distance_mode.setCurrentIndex(self.distance_mode.findData(geometry['distance_mode']))
        self._sync_geometry_controls()

    def _profile(self):
        profile = default_profile()
        profile['use_recorded_geometry'] = False
        geometry = profile['geometry']
        for key, field in self.geometry_fields.items():
            geometry[key] = field.value()
        geometry['camera_top_center'] = self.camera_centered.isChecked()
        geometry['distance_mode'] = self.distance_mode.currentData()
        return profile

    @property
    def busy(self):
        return self._worker is not None

    def choose_video(self):
        filename, _ = QFileDialog.getOpenFileName(self, '选择视频', self.source_path.text(),
                                                   self.VIDEO_FILTER)
        if filename:
            self.set_video(filename)

    def choose_output(self):
        initial = self.output_path.text() or str(Path.home() / 'gaze.txt')
        filename, _ = QFileDialog.getSaveFileName(
            self, '保存注视点数据', initial, '文本文件 (*.txt)',
            options=QFileDialog.Option.DontConfirmOverwrite)
        if filename:
            path = Path(filename)
            if path.suffix.lower() != '.txt':
                path = path.with_name(f'{path.name}.txt')
            self.output_path.setText(str(path))

    def set_video(self, filename):
        source = Path(filename)
        if self.busy or not source.is_file():
            return
        suggested = source.with_name(f'{source.stem}_gaze.txt')
        number = 2
        while suggested.exists():
            suggested = source.with_name(f'{source.stem}_gaze_{number}.txt')
            number += 1
        self.source_path.setText(str(source))
        self.output_path.setText(str(suggested))
        self._result = None
        self.open_result.setEnabled(False)
        self.start_button.setEnabled(True)
        self.progress.hide()
        self.status.setText('可以开始处理')

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.busy and len(urls) == 1 and urls[0].isLocalFile():
            path = Path(urls[0].toLocalFile())
            if path.is_file():
                event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self.busy and len(urls) == 1 and urls[0].isLocalFile():
            self.set_video(urls[0].toLocalFile())
            event.acceptProposedAction()

    def start_processing(self):
        if self.busy:
            return
        source = Path(self.source_path.text())
        destination = Path(self.output_path.text())
        if not source.is_file() or not self.output_path.text():
            self.status.setText('请选择可读取的视频和 TXT 保存位置')
            return
        if not destination.parent.is_dir() or destination.is_dir():
            self.status.setText('TXT 保存位置无效，请重新选择')
            return
        if source.resolve() == destination.resolve():
            self.status.setText('请选择与原视频不同的保存位置')
            return
        if destination.exists() and QMessageBox.question(
                self, '替换文件', f'已存在 {destination.name}，要替换它吗？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            options = self.processing_options() | {'model_id': self.models.currentData()}
        except ValueError as error:
            self.status.setText(str(error))
            return
        self._worker = VideoProcessingWorker(source, destination, self._profile(), options, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.completed.connect(self._on_completed)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.finished.connect(self._on_finished)
        self._result = None
        self.open_result.setEnabled(False)
        self.files_card.setEnabled(False)
        self.geometry_card.setEnabled(False)
        self.start_button.setEnabled(False)
        self.start_button.hide()
        self.pause_button.setText('暂停')
        self.pause_button.setEnabled(True)
        self.pause_button.show()
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText('正在打开视频并加载模型…')
        self._worker.start()
        self.busy_changed.emit(True)

    def toggle_pause(self):
        worker = self._worker
        if worker is None or worker.control.is_cancelled():
            return
        paused = not worker.control.is_paused()
        worker.control.set_paused(paused)
        self.pause_button.setText('继续' if paused else '暂停')
        self.status.setText('已暂停' if paused else '正在继续处理…')

    def request_stop(self):
        if self.busy:
            self._worker.control.cancel()
            self.pause_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.status.setText('正在取消处理…')

    def _on_progress(self, done, total):
        if not self._worker or self._worker.control.is_cancelled() or self._worker.control.is_paused():
            return
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(min(99, int(100 * done / total)))
        self.status.setText(f'正在处理视频，已完成 {done} 帧')

    def _on_completed(self, result):
        self._result = Path(result['path'])
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        valid = result['valid_frames']
        model = dict(model_choices()).get(result['model_id'], result['model_id'])
        if valid:
            self.status.setText(f'{model}，TXT 已保存，有效注视帧 {valid} / {result["frames"]}')
        else:
            self.status.setText(f'{model}，TXT 已保存，视频中未识别到有效注视点')
        self.open_result.setEnabled(self._result.is_file())

    def _on_failed(self, message):
        self.progress.hide()
        self.status.setText(f'处理失败：{message}')

    def _on_cancelled(self):
        self.progress.hide()
        destination = self._worker.destination
        if destination.is_file():
            self._result = destination
            self.open_result.setEnabled(True)
            self.status.setText('已取消处理，原有 TXT 已保留')
        else:
            self.status.setText('已取消处理')

    def _on_finished(self):
        worker = self._worker
        self._worker = None
        worker.deleteLater()
        self.files_card.setEnabled(True)
        self.geometry_card.setEnabled(True)
        self.start_button.setEnabled(True)
        self.start_button.show()
        self.pause_button.hide()
        self.stop_button.hide()
        self.busy_changed.emit(False)

    def _open_result(self):
        if self._result and self._result.is_file():
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._result))):
                return
            self.status.setText(f'请手动打开 TXT：{self._result}')
        else:
            self.status.setText('TXT 文件已移动或删除')
