"""Distribution and gaze replay for one or several processed experiments."""
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QImage, QPainter, QPixmap
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                             QScrollArea, QSizePolicy, QSlider, QStackedWidget, QTabWidget,
                             QVBoxLayout, QWidget)

from ui_components import button, label
from window_chrome import install_chrome


class VisualTask(QThread):
    progress = pyqtSignal(int, str)
    done = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(self, folders, parent=None):
        super().__init__(parent)
        self.folders = folders

    def run(self):
        total = len(self.folders)
        for index, folder in enumerate(self.folders):
            def progress(value, message):
                if total > 1:
                    message = f'{index + 1}/{total}  {message}'
                self.progress.emit((index * 100 + value) // total, message)

            try:
                from experiment_spatial import ensure_spatial_views
                from experiment_visuals import ensure_session_visuals
                from processor_service import completed_result, processed_folder

                folder = processed_folder(folder)
                paths = ensure_session_visuals(folder, on_progress=lambda value, message:
                                               progress(round(value * .9), message))
                try:
                    progress(91, '正在核对散点图')
                    scatter_paths = ensure_spatial_views(folder, completed_result(folder))
                    paths['scatter_inside_path'] = str(scatter_paths['spatial_inside_path'])
                    paths['scatter_full_path'] = str(scatter_paths['spatial_path'])
                except (OSError, RuntimeError, ValueError) as error:
                    paths['scatter_error'] = str(error)
                    paths['scatter_full_path'] = paths['distribution_path']
                progress(100, '轨迹已准备')
                self.done.emit(index, paths)
            except Exception as error:
                self.failed.emit(index, str(error))


class ImageView(QLabel):
    """Paint the source image directly, with cursor-anchored zoom and hand panning."""

    def __init__(self):
        super().__init__()
        self.original = QPixmap()
        self.actual_size = False
        self.zoom_factor = 1.0
        self.pan_offset = QPointF()
        self._drag_origin = None
        self._drag_offset = QPointF()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(240, 180)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setStyleSheet('background:#FFFFFF;border:1px solid #DDDDDD;border-radius:8px;')
        self.setAccessibleName('分析图表，可缩放和拖动')
        self.setToolTip('滚轮缩放，拖动查看，双击适应窗口')

    def clear(self):
        super().clear()
        self.original = QPixmap()
        self.fit()

    def load(self, path):
        self.original = QPixmap(str(path))
        self.update_image()

    def load_video_frame(self, path):
        import cv2
        cap = cv2.VideoCapture(str(path))
        try:
            ok, frame = cap.read()
        finally:
            cap.release()
        if ok:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                           QImage.Format.Format_RGB888).copy()
            self.original = QPixmap.fromImage(image)
            self.update_image()

    def set_actual_size(self, enabled):
        self.actual_size = enabled
        if enabled and not self.original.isNull():
            self.zoom_factor = max(1.0, 1.0 / (self.devicePixelRatioF() * self.fit_scale()))
            self.pan_offset = QPointF()
            self.update()
        else:
            self.fit()

    def update_image(self):
        self.fit()

    def fit(self):
        self.actual_size = False
        self.zoom_factor = 1.0
        self.pan_offset = QPointF()
        self._drag_origin = None
        self.setCursor(Qt.CursorShape.OpenHandCursor if not self.original.isNull()
                       else Qt.CursorShape.ArrowCursor)
        self.update()

    def image_bounds(self):
        return QRectF(self.contentsRect().adjusted(2, 2, -2, -2))

    def fit_scale(self):
        if self.original.isNull():
            return 1.0
        bounds = self.image_bounds()
        return max(1e-6, min(bounds.width() / self.original.width(),
                             bounds.height() / self.original.height()))

    def image_rect(self):
        bounds = self.image_bounds()
        scale = self.fit_scale() * self.zoom_factor
        width, height = self.original.width() * scale, self.original.height() * scale
        center = bounds.center() + self.pan_offset
        return QRectF(center.x() - width / 2, center.y() - height / 2, width, height)

    def constrain_pan(self):
        bounds = self.image_bounds()
        image = self.image_rect()
        limit_x = max(0.0, (image.width() - bounds.width()) / 2)
        limit_y = max(0.0, (image.height() - bounds.height()) / 2)
        self.pan_offset = QPointF(max(-limit_x, min(limit_x, self.pan_offset.x())),
                                 max(-limit_y, min(limit_y, self.pan_offset.y())))

    def zoom_at(self, factor, position):
        if self.original.isNull():
            return
        previous = self.zoom_factor
        self.zoom_factor = max(1.0, min(32.0, previous * factor))
        anchor = position - self.image_bounds().center()
        self.pan_offset = anchor - (anchor - self.pan_offset) * (self.zoom_factor / previous)
        self.actual_size = False
        self.constrain_pan()
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.original.isNull():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setClipRect(self.image_bounds())
            painter.drawPixmap(self.image_rect(), self.original, QRectF(self.original.rect()))

    def wheelEvent(self, event):
        if self.original.isNull():
            event.ignore()
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self.zoom_at(1.0015 ** delta, event.position())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.original.isNull():
            self._drag_origin = event.position()
            self._drag_offset = QPointF(self.pan_offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            self.pan_offset = self._drag_offset + event.position() - self._drag_origin
            self.constrain_pan()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            self._drag_origin = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.original.isNull():
            self.fit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self.constrain_pan()
            self.update()
        return handled

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.constrain_pan()
        self.update()


class ExperimentPanel(QObject):
    def __init__(self, folder, parent, *, comparison, record):
        super().__init__(parent)
        self.paths = {}
        self.scatter_path = None
        self.show_screen_outside = False
        self.plot = QWidget()
        plot_layout = QVBoxLayout(self.plot)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        self.distribution = ImageView()
        self.replay = QWidget()
        replay_layout = QVBoxLayout(self.replay)
        replay_layout.setContentsMargins(0, 8, 0, 0)
        segment = record.get('segment_index')
        count = record.get('segment_count')
        section = f'第 {segment} / {count} 段' if type(segment) is int and type(count) is int else ''
        if comparison or section:
            person = str(record.get('name') or '').strip()
            identifier = record.get('participant_id')
            identifier = '' if identifier is None else str(identifier).strip()
            title = '　'.join(part for part in (person, f'编号 {identifier}' if identifier else '', section) if part)
            timestamp = self.record_time(record.get('created'), folder)
            for layout in (plot_layout, replay_layout):
                header = QHBoxLayout()
                name = label(title or ('实验记录' if timestamp else folder.name), 'CardTitle')
                name.setTextFormat(Qt.TextFormat.PlainText)
                name.setWordWrap(True)
                name.setToolTip(str(folder))
                header.addWidget(name, 1)
                if timestamp:
                    recorded_at = label(timestamp, 'Muted')
                    recorded_at.setTextFormat(Qt.TextFormat.PlainText)
                    recorded_at.setToolTip(str(folder))
                    header.addWidget(recorded_at, alignment=Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(header)
        self.plot_notice = self.notice(plot_layout)
        self.replay_notice = self.notice(replay_layout)
        plot_layout.addWidget(self.distribution, 1)
        self.open_plot = button('打开散点图', self.open_scatter)
        if comparison:
            plot_layout.addWidget(self.open_plot, 0, Qt.AlignmentFlag.AlignLeft)
        self.poster = ImageView()
        self.video = QVideoWidget()
        self.video.setMinimumSize(240, 180)
        self.video_stack = QStackedWidget()
        self.video_stack.setMinimumSize(240, 180)
        self.video_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.video_stack.addWidget(self.poster)
        self.video_stack.addWidget(self.video)
        replay_layout.addWidget(self.video_stack, 1)
        timeline = QHBoxLayout()
        self.position = label('00:00 / 00:00')
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.setAccessibleName('回放位置')
        timeline.addWidget(self.seek, 1)
        timeline.addWidget(self.position)
        replay_layout.addLayout(timeline)
        controls = QHBoxLayout()
        self.play = button('播放', self.toggle_play, primary=True)
        self.open_video = button('打开视频', lambda: self.open_file('video_path'))
        controls.addWidget(self.play)
        controls.addWidget(self.open_video)
        controls.addStretch()
        replay_layout.addLayout(controls)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setMuted(True)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.durationChanged.connect(self.duration_changed)
        self.player.positionChanged.connect(self.position_changed)
        self.player.playbackStateChanged.connect(self.playback_changed)
        self.player.errorOccurred.connect(self.player_error)
        self.seek.sliderMoved.connect(self.player.setPosition)
        for control in (self.play, self.open_video, self.open_plot, self.seek):
            control.setEnabled(False)

    @staticmethod
    def record_time(value, folder):
        try:
            return datetime.fromisoformat(value or '').strftime('%Y-%m-%d %H:%M:%S')
        except (TypeError, ValueError):
            try:
                return datetime.strptime(folder.name[:15], '%Y%m%d_%H%M%S').strftime('%Y-%m-%d %H:%M:%S')
            except ValueError:
                return ''

    @staticmethod
    def notice(layout):
        notice = label('')
        notice.setTextFormat(Qt.TextFormat.PlainText)
        notice.setWordWrap(True)
        notice.hide()
        layout.addWidget(notice)
        return notice

    def show_result(self, paths):
        self.paths.update(paths)
        self.show_scatter(self.show_screen_outside)
        self.show_replay(paths)

    def show_replay(self, paths):
        self.paths.update(paths)
        self.stop()
        self.replay_notice.hide()
        self.video_stack.setCurrentWidget(self.poster)
        self.poster.load_video_frame(paths['video_path'])
        self.player.setSource(QUrl.fromLocalFile(str(paths['video_path'])))
        for control in (self.play, self.open_video, self.seek):
            control.setEnabled(True)

    def show_scatter(self, full):
        self.show_screen_outside = full
        if not self.paths:
            return
        key = 'scatter_full_path' if full else 'scatter_inside_path'
        path = self.paths.get(key)
        self.scatter_path = Path(path) if path else None
        self.distribution.clear()
        self.distribution.original = QPixmap()
        if self.scatter_path and self.scatter_path.is_file():
            self.distribution.load(self.scatter_path)
        loaded = not self.distribution.original.isNull()
        self.open_plot.setEnabled(loaded)
        self.distribution.setVisible(loaded)
        if not loaded:
            self.plot_notice.setText(self.paths.get('scatter_error') or '此记录的散点图无法打开')
        self.plot_notice.setVisible(not loaded)

    def open_scatter(self):
        if self.scatter_path and self.scatter_path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.scatter_path)))

    def show_error(self, message):
        for notice in (self.plot_notice, self.replay_notice):
            notice.setText(message.replace(chr(183), ' '))
            notice.show()

    def player_error(self, *_):
        if self.player.error() != QMediaPlayer.Error.NoError:
            self.replay_notice.setText('内置播放器无法播放，可点击“打开视频”查看')
            self.replay_notice.show()

    @staticmethod
    def clock(milliseconds):
        seconds = max(0, int(milliseconds) // 1000)
        return f'{seconds // 60:02d}:{seconds % 60:02d}'

    def duration_changed(self, duration):
        self.seek.setRange(0, max(0, duration))
        self.position_changed(self.player.position())

    def position_changed(self, position):
        if not self.seek.isSliderDown():
            self.seek.setValue(position)
        self.position.setText(f'{self.clock(position)} / {self.clock(self.player.duration())}')

    def playback_changed(self, state):
        self.play.setText('暂停' if state == QMediaPlayer.PlaybackState.PlayingState else '播放')

    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.start_playback()

    def start_playback(self):
        if self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            self.player.setPosition(0)
        self.video_stack.setCurrentWidget(self.video)
        self.player.play()

    def open_file(self, key):
        path = self.paths.get(key)
        if path and Path(path).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def stop(self):
        self.player.stop()
        self.player.setSource(QUrl())


class ExperimentViewer(QDialog):
    def __init__(self, folder, parent=None, *, records=None):
        super().__init__(parent)
        folders = [folder] if isinstance(folder, (str, Path)) else folder
        self.folders = tuple(dict.fromkeys(Path(path) for path in folders))
        if not self.folders:
            raise ValueError('请选择要查看的实验记录')
        self.folder = self.folders[0]
        self.task = None
        self.comparison = len(self.folders) > 1
        self.setWindowTitle('实验轨迹对比' if self.comparison else '实验轨迹')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        width, height = (1040, 640) if self.comparison else (820, 560)
        available = self.screen().availableGeometry()
        self.resize(min(width, available.width() - 40), min(height, available.height() - 40))
        self.setMinimumSize(620, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)
        install_chrome(self, layout)
        records = records or {}
        self.panels = [ExperimentPanel(path, self, comparison=self.comparison, record=records.get(str(path), {}))
                       for path in self.folders]
        first = self.panels[0]
        self.paths, self.distribution, self.poster = first.paths, first.distribution, first.poster
        self.player, self.play, self.open_video, self.seek = first.player, first.play, first.open_video, first.seek
        self.open_plot = first.open_plot
        self.tabs = QTabWidget()
        self.tabs.addTab(self.gallery('plot'), '散点图')
        self.tabs.addTab(self.gallery('replay'), '注视点回放')
        layout.addWidget(self.tabs, 1)
        self.status = label('正在准备轨迹')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        bottom = QHBoxLayout()
        self.show_outside = QCheckBox('显示屏幕外点')
        self.show_outside.setAccessibleName('散点图显示屏幕外点')
        self.show_outside.toggled.connect(self.toggle_scatter_range)
        bottom.addWidget(self.show_outside)
        self.play_all = None
        if self.comparison:
            self.play_all = button('全部播放', self.toggle_all, primary=True)
            play_size = self.play_all.sizePolicy()
            play_size.setRetainSizeWhenHidden(True)
            self.play_all.setSizePolicy(play_size)
            self.play_all.hide()
            self.play_all.setEnabled(False)
            for panel in self.panels:
                panel.player.playbackStateChanged.connect(self.update_play_all)
            bottom.addWidget(self.play_all)
        else:
            plot_size = self.open_plot.sizePolicy()
            plot_size.setRetainSizeWhenHidden(True)
            self.open_plot.setSizePolicy(plot_size)
            bottom.addWidget(self.open_plot)
        bottom.addStretch()
        self.back = button('返回', self.reject)
        bottom.addWidget(self.back)
        layout.addLayout(bottom)
        self.tabs.currentChanged.connect(self.tab_changed)
        QTimer.singleShot(0, self.prepare)

    def gallery(self, attribute):
        if not self.comparison:
            return getattr(self.panels[0], attribute)
        area = QScrollArea()
        area.setWidgetResizable(True)
        contents = QWidget()
        grid = QGridLayout(contents)
        grid.setContentsMargins(0, 0, 2, 2)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(14)
        for index, panel in enumerate(self.panels):
            grid.addWidget(getattr(panel, attribute), index // 2, index % 2)
            grid.setRowStretch(index // 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        area.setWidget(contents)
        return area

    @property
    def busy(self):
        return self.task is not None and self.task.isRunning()

    def prepare(self):
        self.task = VisualTask(self.folders, self)
        self.task.progress.connect(self.on_progress)
        self.task.done.connect(self.show_result)
        self.task.failed.connect(self.show_error)
        self.task.finished.connect(self.prepared)
        self.back.setEnabled(False)
        self.task.start()

    def on_progress(self, value, message):
        self.progress.setValue(value)
        self.status.setText(message.replace(chr(183), ' '))

    def show_result(self, index, paths):
        self.panels[index].show_result(paths)

    def show_error(self, index, message):
        self.panels[index].show_error(message)

    def prepared(self):
        self.progress.hide()
        self.status.hide()
        self.back.setEnabled(True)
        if self.play_all is not None:
            self.play_all.setEnabled(any(panel.paths for panel in self.panels))

    def tab_changed(self, index):
        self.show_outside.setEnabled(index == 0)
        if not self.comparison:
            self.open_plot.setVisible(index == 0)
        if index == 0:
            for panel in self.panels:
                panel.player.pause()
        if self.play_all is not None:
            self.play_all.setVisible(index == 1)

    def toggle_scatter_range(self, show_outside):
        for panel in self.panels:
            panel.show_scatter(show_outside)

    def is_playing(self):
        return any(panel.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                   for panel in self.panels)

    def update_play_all(self, *_):
        self.play_all.setText('全部暂停' if self.is_playing() else '全部播放')

    def toggle_all(self):
        pause = self.is_playing()
        for panel in self.panels:
            if not panel.paths:
                continue
            if pause:
                panel.player.pause()
            else:
                panel.start_playback()

    def done(self, result):
        if self.busy:
            return
        for panel in self.panels:
            panel.stop()
        super().done(result)

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
            return
        for panel in self.panels:
            panel.stop()
        event.accept()
