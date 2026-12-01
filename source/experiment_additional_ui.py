"""View saved spatial, temporal, spectral and calibration analysis for experiments."""

import csv
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean

from PyQt6.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QProgressBar,
    QScrollArea, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from experiment_plot_paths import experiment_plot_path
from experiment_viewer import ExperimentPanel, ImageView
from ui_components import button, label
from window_chrome import install_chrome


class _AnalysisTask(QThread):
    progress = pyqtSignal(int, str)
    replay_ready = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(self, folders, parent, *, stft_window_s, replay=False):
        super().__init__(parent)
        self.folders = tuple(folders)
        self.stft_window_s = stft_window_s
        self.replay = replay

    def run(self):
        total = len(self.folders)
        for index, folder in enumerate(self.folders):
            def report(value, message):
                self.progress.emit(round((100 * index + value) / total), message)

            try:
                if self.replay:
                    from experiment_visuals import ensure_session_visuals
                    self.replay_ready.emit(index, ensure_session_visuals(folder, on_progress=report))
                else:
                    self.ensure_record(folder, stft_window_s=self.stft_window_s, on_progress=report)
            except Exception as error:
                self.failed.emit(index, str(error) or '实验分析未能生成')

    @staticmethod
    def ensure_record(folder, **options):
        from experiment_additional import ensure_experiment_analysis
        from processor_service import completed_result

        result = completed_result(folder)
        if result is None:
            raise ValueError('未找到可核对的坐标数据，可重新处理原始实验记录。')
        ensure_experiment_analysis(folder, result, **options)


def _read_report(path):
    try:
        if path.stat().st_size <= 2 * 1024 * 1024:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            return data if isinstance(data, dict) else {}
    except (OSError, UnicodeError, ValueError):
        pass
    return {}


def _plain_label(text, kind=None):
    widget = label(text, kind, wrap=True)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


def _open_file(path):
    if path and path.is_file():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))


def _plot_path(folder, filename):
    try:
        return experiment_plot_path(folder, filename)
    except (OSError, ValueError):
        return None


class _PlotPanel(QWidget):
    def __init__(self, filename, *, full_figure=None, missing='此记录暂无这项图表'):
        super().__init__()
        self.filename = filename
        self.full_figure = full_figure
        self.missing = missing
        self.folder = None
        self.show_outside = False
        self.path = None
        self.image = ImageView()
        self.image_scroll = QScrollArea()
        self.image_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.image_scroll.setWidgetResizable(True)
        self.image_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.image_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.image_scroll.setWidget(self.image)
        self.notice = _plain_label('', 'Muted')
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_image = button('适应窗口', self.image.fit)
        self.open_image = button('打开原图', lambda: _open_file(self.path))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.addWidget(self.image_scroll, 1)
        layout.addWidget(self.notice, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.zoom_image)
        buttons.addWidget(self.open_image)
        buttons.addStretch()
        layout.addLayout(buttons)

    def set_folder(self, folder):
        self.folder = folder
        self.load_plot()

    def set_show_outside(self, enabled):
        self.show_outside = enabled
        self.load_plot()

    def load_plot(self):
        if self.folder is None:
            return
        filename = self.full_figure if self.show_outside else self.filename
        self.path = _plot_path(self.folder, filename)
        self.image.clear()
        if self.path and self.path.is_file():
            self.image.load(self.path)
            exists = not self.image.original.isNull()
            self.notice.setText('此图无法打开')
        else:
            exists = False
            self.image.original = QPixmap()
            self.notice.setText(self.missing)
        self.image_scroll.setVisible(exists)
        self.notice.setVisible(not exists)
        self.zoom_image.setEnabled(exists)
        self.open_image.setEnabled(exists)


_CALIBRATION_COLUMNS = (
    ('pre_dx_cm', '前 X'), ('pre_dy_cm', '前 Y'), ('pre_mean_radial_cm', '前距靶'),
    ('post_dx_cm', '后 X'), ('post_dy_cm', '后 Y'), ('post_mean_radial_cm', '后距靶'),
    ('delta_dx_cm', 'ΔX'), ('delta_dy_cm', 'ΔY'), ('delta_mean_radial_cm', 'Δ距靶'),
    ('shift_cm', '中心位移'),
)


def _calibration_number(value):
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _format_cm(value):
    return '—' if value is None else f'{value:.3f}'


def _calibration_rows(path):
    try:
        if path.is_symlink() or path.stat().st_size > 256_000:
            return []
        with path.open(encoding='utf-8-sig', newline='') as stream:
            target_ids = set(map(str, range(9)))
            return [row for row in csv.DictReader(stream, delimiter='\t') if row.get('target_id') in target_ids]
    except (OSError, ValueError, csv.Error):
        return []


class _CalibrationTable(QWidget):
    filename = 'calibration_drift.tsv'

    def __init__(self):
        super().__init__()
        self.path = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.notice = _plain_label('', 'Muted')
        layout.addWidget(self.notice)
        self.points = self.table(('点位', *(title for _, title in _CALIBRATION_COLUMNS)))
        self.points.setAccessibleName('前后校准逐点偏差，厘米')
        self.points.horizontalHeaderItem(len(_CALIBRATION_COLUMNS)).setToolTip('X、Y 差值构成的二维位移距离')
        layout.addWidget(self.points, 1)
        self.summary = self.table(('距靶误差汇总', '配对点数', '平均', '最小', '最大'))
        self.summary.setAccessibleName('配对点距靶误差汇总，厘米')
        self.summary.setFixedHeight(120)
        layout.addWidget(self.summary)
        self.open_table = button('打开 TSV', lambda: _open_file(self.path))
        layout.addWidget(self.open_table, 0, Qt.AlignmentFlag.AlignLeft)

    @staticmethod
    def table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(27)
        return table

    @staticmethod
    def fill(table, rows):
        table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, value in enumerate(row):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(index, column, cell)

    def set_folder(self, folder):
        self.path = _plot_path(folder, self.filename)
        rows = _calibration_rows(self.path) if self.path else []
        cells = [[_calibration_number(row.get(key)) for key, _ in _CALIBRATION_COLUMNS] for row in rows]
        has_values = any(value is not None for row in cells for value in row)
        self.fill(self.points, [(str(int(row['target_id']) + 1), *map(_format_cm, values))
                                for row, values in zip(rows, cells)])
        radial_errors = [(values[2], values[5], values[8]) for values in cells]
        paired = [errors for errors in radial_errors if None not in errors]
        self.fill(self.summary, [
            (label, str(len(values)), _format_cm(mean(values)), _format_cm(min(values)), _format_cm(max(values)))
            for label, values in zip(('前校准', '后校准', '后减前'), zip(*paired))
        ])
        if has_values:
            self.notice.setText(f'已配对 {len(paired)}/{len(rows)} 点。单位为厘米，Δ 为后减前。')
        else:
            self.notice.setText('此记录暂无可用的前后校准数据。')
        self.points.setVisible(has_values)
        self.summary.setVisible(bool(paired))
        self.open_table.setEnabled(bool(self.path and self.path.is_file() and not self.path.is_symlink()))


def _record_title(folder, meta):
    date = meta.get('created_local') or meta.get('created')
    try:
        date = datetime.fromisoformat(date).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        date = ''
    segment = meta.get('segment_index')
    if type(segment) is int:
        return f'{date} 第 {segment} 段'.strip()
    return date or folder.name


class ExperimentAdditionalDialog(QDialog):
    """Browse up to two acquisitions for a single participant and model."""

    def __init__(self, folders, parent=None, *, records=None, stft_window_s=None):
        super().__init__(parent)
        if isinstance(folders, (str, Path)):
            folders = [folders]
        self.folders = tuple(dict.fromkeys(Path(folder) for folder in folders))
        if not 1 <= len(self.folders) <= 2:
            raise ValueError('请选择一至两条实验记录')
        self.stft_window_s = stft_window_s
        records = records or {}
        metadata = {folder: records.get(str(folder)) or _read_report(folder / 'session.json')
                    for folder in self.folders}
        self.task = None
        self.prepared = set()
        self.errors = {}
        self.charts = {}
        self.chart_pages = {}
        self.spatial_panels = []
        self.setWindowTitle('实验分析')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        available = self.screen().availableGeometry()
        self.resize(min(1160, available.width() - 40), min(790, available.height() - 40))
        self.setMinimumSize(620, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)
        install_chrome(self, layout)

        first = metadata[self.folders[0]]
        person = first.get('participant') or {}
        identifier = first.get('participant_id') or person.get('participant_id')
        name = first.get('name') or person.get('name')
        from model_runtime import experiment_models
        model = first.get('model_id')
        name_model = dict(experiment_models()).get(model, model)
        header = '　'.join(str(value) for value in (name, f'编号 {identifier}' if identifier else '', name_model)
                           if value)
        if header:
            layout.addWidget(_plain_label(header, 'CardTitle'))
        self.show_outside = QCheckBox('显示屏幕外点')
        self.show_outside.setAccessibleName('散点图显示屏幕外点')
        self.show_outside.toggled.connect(self.change_spatial_range)

        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        specs = (
            ('空间分布', 'spatial_inside.png', 'spatial_analysis.png'),
            ('时域位移', 'time_series.png', None),
            ('Welch 频域', 'welch.png', None),
            ('STFT 时频', 'stft.png', None),
            ('分钟稳定性', 'stability.png', None),
            ('偏离靶心', 'off_target.png', None),
            ('前后校准偏差', 'calibration_drift.png', None),
            ('校准逐点数据', 'calibration_drift.tsv', None),
        )
        for title, filename, full_figure in specs:
            panels = tuple(_CalibrationTable() if filename == 'calibration_drift.tsv'
                           else _PlotPanel(filename, full_figure=full_figure) for _ in self.folders)
            contents = self.gallery(panels, metadata)
            self.charts[filename] = panels
            if full_figure:
                self.spatial_panels.extend(panels)
            self.tabs.addTab(contents, title)
            self.chart_pages[contents] = filename
        self.replay_panels = tuple(ExperimentPanel(folder, self, comparison=False, record={})
                                   for folder in self.folders)
        for panel in self.replay_panels:
            panel.plot.setParent(self)
            panel.plot.hide()
        self.replay_page = self.gallery(tuple(panel.replay for panel in self.replay_panels), metadata)
        self.tabs.insertTab(1, self.replay_page, '注视点回放')
        layout.addWidget(self.tabs, 1)
        self.status = _plain_label('', 'Muted')
        self.status.hide()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        actions.addWidget(self.show_outside)
        self.play_all = button('全部播放', self.toggle_all)
        play_size = self.play_all.sizePolicy()
        play_size.setRetainSizeWhenHidden(True)
        self.play_all.setSizePolicy(play_size)
        self.play_all.hide()
        self.play_all.setEnabled(False)
        for panel in self.replay_panels:
            panel.player.playbackStateChanged.connect(self.update_play_all)
        actions.addWidget(self.play_all)
        actions.addStretch()
        self.back = button('返回', self.reject)
        actions.addWidget(self.back)
        layout.addLayout(actions)
        self.tabs.currentChanged.connect(self.tab_changed)
        QTimer.singleShot(0, self.tab_changed)

    def gallery(self, panels, metadata):
        wrapper = QWidget()
        row = QHBoxLayout(wrapper)
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        for folder, panel in zip(self.folders, panels):
            column = QVBoxLayout()
            title = _plain_label(_record_title(folder, metadata[folder]), 'CardTitle')
            title.setContentsMargins(10, 0, 10, 0)
            column.addWidget(title)
            column.addWidget(panel, 1)
            row.addLayout(column, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(wrapper)
        return scroll

    def change_spatial_range(self, enabled):
        for panel in self.spatial_panels:
            panel.set_show_outside(enabled)

    def tab_changed(self, *_):
        page = self.tabs.currentWidget()
        replay = page == self.replay_page
        filename = self.chart_pages.get(page)
        self.show_outside.setEnabled(filename == 'spatial_inside.png')
        self.play_all.setVisible(replay and len(self.replay_panels) == 2)
        if not replay:
            for panel in self.replay_panels:
                panel.player.pause()
        if self.task is not None:
            return
        kind = 'replay' if replay else 'charts'
        if kind in self.prepared:
            self.show_errors(kind)
            return
        self.start_task(kind)

    def start_task(self, kind):
        task = _AnalysisTask(self.folders, self, stft_window_s=self.stft_window_s, replay=kind == 'replay')
        self.task = task
        self.errors[kind] = []
        task.progress.connect(self.show_progress)
        task.failed.connect(lambda index, message: self.failure(kind, index, message))
        task.replay_ready.connect(self.load_replay)
        task.finished.connect(lambda: self.finish_analysis(kind, task))
        self.back.setEnabled(False)
        self.show_progress(0, '正在准备注视点回放' if kind == 'replay' else '正在准备分析图表')
        self.progress.show()
        task.start()

    def load_replay(self, index, paths):
        panel = self.replay_panels[index]
        try:
            panel.show_replay(paths)
            self.play_all.setEnabled(True)
        except (OSError, RuntimeError, ValueError) as error:
            self.failure('replay', index, str(error))

    def is_playing(self):
        return any(panel.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                   for panel in self.replay_panels)

    def update_play_all(self, *_):
        self.play_all.setText('全部暂停' if self.is_playing() else '全部播放')

    def toggle_all(self):
        pause = self.is_playing()
        for panel in self.replay_panels:
            if panel.play.isEnabled():
                if pause:
                    panel.player.pause()
                else:
                    panel.start_playback()

    def show_progress(self, value, message):
        self.progress.setValue(value)
        self.status.setText(message)
        self.status.show()

    def failure(self, kind, index, message):
        if kind == 'replay':
            self.replay_panels[index].show_error(message)
        else:
            self.errors[kind].append(f'第 {index + 1} 条记录：{message}')

    def show_errors(self, kind):
        messages = self.errors.get(kind, ())
        self.status.setText('\n'.join(messages))
        self.status.setVisible(bool(messages))

    def finish_analysis(self, kind, task):
        self.task = None
        self.prepared.add(kind)
        if kind == 'charts':
            for panels in self.charts.values():
                for folder, panel in zip(self.folders, panels):
                    panel.set_folder(folder)
        task.deleteLater()
        self.back.setEnabled(True)
        self.progress.hide()
        self.tab_changed()

    def stop_playback(self):
        for panel in self.replay_panels:
            panel.stop()

    def done(self, result):
        if self.task is None:
            self.stop_playback()
            super().done(result)

    def closeEvent(self, event):
        if self.task is None:
            self.stop_playback()
            super().closeEvent(event)
        else:
            event.ignore()


class _PersonReportTask(QThread):
    progress = pyqtSignal(int, str)
    completed = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, folders, destination, parent, *, stft_window_s, model_id=None):
        super().__init__(parent)
        self.folders = tuple(folders)
        self.destination = Path(destination)
        self.stft_window_s = stft_window_s
        self.model_id = model_id

    def run(self):
        try:
            from experiment_pdf_report import export_person_reports

            reports = export_person_reports(self.folders, self.destination, stft_window_s=self.stft_window_s,
                                            on_progress=self.progress.emit, model_id=self.model_id)
            if not reports:
                raise ValueError('选中的实验没有生成个人报告。')
        except Exception as error:
            self.failed.emit(str(error) or '无法生成个人报告')
        else:
            self.completed.emit(reports)


class PersonReportDialog(QDialog):
    """Export personal reports and keep the window open until the worker stops."""

    def __init__(self, folders, destination, parent=None, *, stft_window_s=None, model_id=None):
        super().__init__(parent)
        self.destination = Path(destination)
        self.model_id = model_id
        self.setWindowTitle('导出个人 PDF')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)
        install_chrome(self, layout, resizable=False)
        self.status = _plain_label('正在准备个人报告')
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setAccessibleName('个人报告导出进度')
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.output = _plain_label(str(self.destination), 'Muted')
        layout.addWidget(self.output)
        actions = QHBoxLayout()
        actions.addStretch()
        self.open_destination = button('打开保存文件夹', self.open_folder)
        self.open_destination.setEnabled(False)
        actions.addWidget(self.open_destination)
        self.back = button('返回', self.reject)
        self.back.setEnabled(False)
        actions.addWidget(self.back)
        layout.addLayout(actions)

        self.task = _PersonReportTask(folders, self.destination, self, stft_window_s=stft_window_s,
                                     model_id=model_id)
        self.task.progress.connect(self.show_progress)
        self.task.completed.connect(self.show_success)
        self.task.failed.connect(self.show_failure)
        self.task.finished.connect(self.finish_export)
        self.task.start()

    def show_progress(self, value, message):
        self.progress.setValue(value)
        self.status.setText(message)

    def show_success(self, reports):
        self.show_progress(100, f'已导出 {len(reports)} 份个人 PDF')
        self.open_destination.setEnabled(True)

    def show_failure(self, message):
        self.status.setText('个人 PDF 导出失败')
        self.output.setText(message)
        self.progress.hide()

    def finish_export(self):
        task, self.task = self.task, None
        task.deleteLater()
        self.back.setEnabled(True)

    def open_folder(self):
        if self.destination.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.destination.resolve())))

    def done(self, result):
        if self.task is None:
            super().done(result)

    def closeEvent(self, event):
        if self.task is None:
            super().closeEvent(event)
        else:
            event.ignore()
