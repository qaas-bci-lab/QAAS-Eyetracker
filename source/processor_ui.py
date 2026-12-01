"""Experiment RGB batch processing with explicit selection and visible file mappings."""
from collections import defaultdict
from pathlib import Path
import json
import os
import queue

from PyQt6.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLineEdit,
    QLabel, QMainWindow, QMessageBox, QProgressBar, QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem,
    QSpinBox, QDoubleSpinBox, QSlider, QTabWidget, QVBoxLayout, QWidget, QPushButton, QStackedWidget, QGridLayout,
)

from app_paths import DATA_ROOT
from processor_data_catalog import ProcessorDataCatalog
from processor_data_library import DataLibraryPage, DataLibraryPicker
from model_runtime import DEFAULT_PROCESSING_MODEL_ID
from processing_control import ProcessingControl
from record_layout import participant_identity
from processor_art import ProcessorLogo, processor_icon
from processor_service import export_mapping, process_batch, scan_sessions, segment_label
from processor_theme import choose_source_directory, choose_source_zip, install_processor_theme, apply_processor_font_size
from test_data_processing_ui import TestDataProcessingPage
from ui_components import button, configure_system_font, label, MODEL_NAMES
from ui_symbols import application_icon, edition_brand_pixmap
from video_processing_ui import VideoProcessingPage
from window_chrome import install_chrome
from processor_workspace_ui import page_header, section_header, field_box, divider, WorkspaceEye, WorkspaceNavButton, AboutHero

_HARDWARE_TASKS = set()
_CATALOG_TASKS = set()


class CatalogSyncTask(QThread):
    failed = pyqtSignal(str)

    def __init__(self, catalog, uploads):
        super().__init__()
        self.catalog, self.uploads = catalog, uploads

    def run(self):
        try:
            self.catalog.purge_expired()
            self.catalog.sync_uploads(self.uploads)
        except Exception as error:
            self.failed.emit(str(error))

_NO_ANALYSIS_MODEL = ''


def _analysis_models(record):
    models = dict(record.get('analysis_models', {}))
    if record.get('complete') and record.get('model_id'):
        model = record['model_id']
        models[model] = record.get('model_name') or models.get(model) or model
    return models


def _record_person(record):
    identifier = str(record.get('participant_id') or '').strip()
    name = str(record.get('name') or '').strip()
    if identifier:
        return 'id:' + identifier, '  '.join(part for part in (identifier, name) if part)
    return 'name:' + name, name or '未记录人员'


def _record_scheme(record):
    return str(record.get('scheme_name') or '').strip() or '未记录方案'


def _pair_key(record, *, same_model=False):
    session = record.get('experiment_session_id')
    participant = participant_identity(record)
    index = record.get('segment_index')
    if session and participant and record.get('segment_count') == 2 and index in (1, 2):
        return session, participant, index, record.get('model_id') if same_model else None
    return None


def _include_paired_records(selected, candidates, *, same_model=False):
    """Expand verified two-segment session pairs, keeping segment order."""
    lookup = defaultdict(list)
    for row in candidates:
        if key := _pair_key(row, same_model=same_model):
            lookup[key].append(row)
    selected_paths = {row['path'] for row in selected}
    result = {}
    for row in selected:
        if row['path'] in result:
            continue
        key = _pair_key(row, same_model=same_model)
        group = [row]
        if key:
            session, participant, segment, model_id = key
            matches = lookup[session, participant, 3 - segment, model_id]
            matching_selection = [match for match in matches if match['path'] in selected_paths]
            preferred = matching_selection or matches
            if len(preferred) == 1:
                group = sorted([row, preferred[0]], key=lambda item: item['segment_index'])
        for item in group:
            result[item['path']] = item
    return list(result.values())


class FolderDropZone(QWidget):
    folderDropped = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('ProcessorDropZone')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)

    @staticmethod
    def dropped_directory(event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            source = Path(urls[0].toLocalFile())
            if source.is_dir() or (source.is_file() and source.suffix.lower() == '.zip'):
                return str(source)
        return None

    def dragEnterEvent(self, event):
        if self.isEnabled() and self.dropped_directory(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        folder = self.dropped_directory(event)
        if self.isEnabled() and folder:
            event.acceptProposedAction()
            self.folderDropped.emit(folder)


class HardwareTask(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def run(self):
        try:
            from processing_hardware import probe_hardware
            self.done.emit(probe_hardware(refresh=True))
        except Exception as error:
            self.failed.emit(str(error))


def text(value):
    return str(value if value is not None else '').replace(chr(183), ' ')


class ScanTask(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(int, str)

    def __init__(self, folder):
        super().__init__()
        self.folder = folder

    def run(self):
        try:
            from experiment_analysis_catalog import discover_analysis_records

            from processor_sources import scan_sources

            records = scan_sources(self.folder, scan_sessions, on_progress=self.progress.emit)
            models = defaultdict(dict)
            for result in discover_analysis_records(records):
                model = result['model_id']
                models[result['path']][model] = result.get('model_name') or model
            self.done.emit([row | {'analysis_models': models[row['path']]} for row in records])
        except Exception as error:
            self.failed.emit(str(error))


class _ProgressTrack(QProgressBar):
    """Keep the percentage outside the painted track and hide it during indeterminate work."""

    def __init__(self, percentage):
        super().__init__()
        self.percentage = percentage
        self.setTextVisible(False)
        self.setAccessibleName('实验处理进度')
        self.valueChanged.connect(self._update_percentage)

    def _update_percentage(self, *_):
        determinate = self.maximum() > self.minimum() and self.value() >= self.minimum()
        value = self.text() if determinate and not self.isHidden() else ''
        self.percentage.setText(value)
        self.percentage.setVisible(bool(value))

    def setRange(self, minimum, maximum):
        super().setRange(minimum, maximum)
        self._update_percentage()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_percentage()

    def hideEvent(self, event):
        self.percentage.hide()
        super().hideEvent(event)


class BatchTask(QThread):
    progress = pyqtSignal(int, str)
    record_done = pyqtSignal(object)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, folders, *, device='cpu', jobs=1, cpu_threads=None,
                 profile=None, start_s=None, end_s=None, model_id=DEFAULT_PROCESSING_MODEL_ID):
        super().__init__()
        self.folders = tuple(folders)
        self.device = device
        self.jobs = jobs
        self.cpu_threads = cpu_threads
        self.profile, self.start_s, self.end_s = profile, start_s, end_s
        self.model_id = model_id
        self.report_count = 0
        self.report_error = ''
        self.control = ProcessingControl()

    def run(self):
        try:
            self.control.checkpoint()
            from processing_hardware import plan_execution, probe_hardware
            plan = plan_execution(self.device, min(self.jobs, max(1, len(self.folders))), self.cpu_threads)
            device, jobs = plan['device'], plan['jobs']
            if device == 'cpu':
                self.progress.emit(0, f"CPU {jobs} 路 × 每路 {plan['threads_per_job']} 推理线程 = {plan['cpu_threads_used']} 线程")
            else:
                gpu = next(item for item in probe_hardware()['cuda_devices'] if item['device'] == device)
                self.progress.emit(0, 'GPU 处理，' + gpu['name'])
            model_options = {'model_id': self.model_id or DEFAULT_PROCESSING_MODEL_ID}
            rows = process_batch(self.folders, retain_raw_rgb=True,
                          on_progress=lambda value, message: self.progress.emit(round(value * .9), message),
                          on_record=self.record_done.emit,
                          should_stop=self.control.is_cancelled, checkpoint=self.control.checkpoint,
                          device=device, jobs=jobs,
                          cpu_threads=plan['cpu_threads_budget'], profile=self.profile,
                          start_s=self.start_s, end_s=self.end_s, **model_options)
            self.save_reports(rows)
            self.done.emit(rows)
        except InterruptedError:
            self.done.emit([])
        except Exception as error:
            self.failed.emit(str(error))

    def save_reports(self, rows):
        folders = [row['analysis_path'] for row in rows if row.get('complete') and row.get('analysis_path')
                   and row.get('status') == '已完成']
        if not folders or self.control.is_cancelled():
            return
        self.progress.emit(90, '正在生成个人 PDF')
        try:
            from experiment_pdf_report import save_processed_person_reports

            reports = save_processed_person_reports(
                folders, stft_window_s=(self.profile or {}).get('stft_window_s'),
                on_progress=lambda value, message: self.progress.emit(90 + round(value * .1), message),
                checkpoint=self.control.checkpoint)
            self.report_count = len(reports)
        except InterruptedError:
            pass
        except Exception as error:
            self.report_error = str(error) or '无法生成个人 PDF'


class ProcessorWindow(QMainWindow):
    def __init__(self, *, preferences_root=None):
        super().__init__()
        configure_system_font()
        self.setWindowTitle('QAAS-Eyetracker 数据处理')
        self.setWindowIcon(application_icon('logo_p1.png'))
        self.setMinimumSize(800, 560)
        self.records = []
        self.mapping_records = []
        self.task = None
        self._preflight_pending = False
        self._preflight_cancelled = False
        self.directory = None
        self.source_paths = []
        self._source_input_dirty = False
        self._active_folders = []
        self._finished_folders = set()
        self.preferences_root = Path(preferences_root) if preferences_root is not None else DATA_ROOT
        self.data_catalog = ProcessorDataCatalog(self.preferences_root / "data_catalog.json")
        from processing_hardware import load_preferences
        preferences = load_preferences(self.preferences_root)
        self.video_processing_enabled = preferences['video_processing_enabled']
        self.ui_font_size = preferences.get('ui_font_size',13)
        self.hardware = None
        self.hardware_task = None
        self._closing = False
        self._preferences_ready = False
        host = QWidget()
        host.setObjectName('ProcessorWorkspace')
        self.setCentralWidget(host)
        self.processor_columns = columns = QHBoxLayout(host)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        self.sidebar = self.build_sidebar()
        columns.addWidget(self.sidebar)

        pages = QVBoxLayout()
        pages.setContentsMargins(0, 0, 0, 0)
        pages.setSpacing(0)
        pages.addWidget(self.build_compact_navigation())
        self.page_stack = QStackedWidget()
        pages.addWidget(self.page_stack, 1)
        columns.addLayout(pages, 1)

        center = QWidget()
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)
        self.main_scroll = main_scroll = QScrollArea()
        main_scroll.setWidgetResizable(True)
        main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        main = QWidget()
        main.setObjectName('ProcessorMain')
        main_scroll.setWidget(main)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(18)
        center_layout.addWidget(main_scroll, 1)
        self.page_stack.addWidget(center)
        layout.addWidget(self.build_heading())
        self.workflow = self.build_workflow()
        layout.addWidget(self.workflow)

        panel = QWidget()
        panel.setObjectName('ProcessorCard')
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(22, 22, 22, 20)
        panel_layout.setSpacing(20)
        layout.addWidget(panel, 1)

        self.directory_card = directory_card = QWidget()
        directory_card.setObjectName('ProcessorCard')
        directory_layout = QVBoxLayout(directory_card)
        directory_layout.setContentsMargins(12, 9, 12, 10)
        directory_layout.setSpacing(6)
        directory_row = QHBoxLayout()
        self.directory_input = QLineEdit()
        self.directory_input.setPlaceholderText('选择原始数据文件夹或 ZIP…')
        self.directory_input.setAccessibleName('原始数据文件夹或 ZIP')
        self.directory_input.returnPressed.connect(self.scan_entered)
        self.directory_input.textEdited.connect(self._source_edited)
        directory_row.addWidget(self.directory_input, 1)
        self.choose_button = self.action('folder', '更换文件夹', self.choose_directory)
        self.zip_button = self.action('folder', '导入 ZIP', self.choose_zip)
        self.scan_button = self.action('search', '扫描记录', self.scan_entered)
        directory_row.addWidget(self.choose_button)
        directory_row.addWidget(self.zip_button)
        self.library_button = self.action('folder', '从数据中选择', lambda: self.choose_from_data('experiment'))
        directory_row.addWidget(self.library_button)
        directory_row.addWidget(self.scan_button)
        directory_layout.addLayout(directory_row)
        directory_card.hide()

        device_card = QWidget()
        device_card.setObjectName('ProcessorFields')
        device_layout = QVBoxLayout(device_card)
        self.device_layout = device_layout
        device_layout.setContentsMargins(0, 0, 0, 0)
        device_layout.setSpacing(16)
        device_fields = QWidget()
        device_fields.setMinimumHeight(58)
        device_row = QHBoxLayout(device_fields)
        device_row.setContentsMargins(0, 0, 0, 0)
        device_row.setSpacing(12)
        self.device_choice = QComboBox()
        self.device_choice.setAccessibleName('处理设备')
        self.device_choice.addItem('自动设备', 'auto')
        self.device_choice.addItem('CPU', 'cpu')
        self.device_choice.addItem('NVIDIA GPU', 'cuda')
        if self.device_choice.findData(preferences['device']) < 0:
            self.device_choice.addItem(preferences['device'], preferences['device'])
        self.device_choice.setCurrentIndex(self.device_choice.findData(preferences['device']))
        self.device_choice.setToolTip('自动优先使用可用的 NVIDIA GPU，否则使用 CPU')
        self.device_choice.setMinimumWidth(130)
        self.device_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.device_choice.setMinimumContentsLength(12)
        self.device_field(device_row, 'cpu', '处理设备', self.device_choice, 2)
        self.cpu_jobs = QSpinBox()
        self.cpu_jobs.setRange(1, 8)
        self.cpu_jobs.setValue(preferences['jobs'])
        self.cpu_jobs.setAccessibleName('同时处理的记录数')
        self.cpu_jobs.setToolTip('CPU 同时处理的记录数，NVIDIA GPU 模式逐条处理')
        self.device_field(device_row, 'cpu', 'CPU 并行', self.cpu_jobs, 1)
        self.cpu_threads = QSpinBox()
        self.cpu_threads.setRange(1, max(1, os.cpu_count() or 1))
        self.cpu_threads.setValue(preferences['cpu_threads'])
        self.cpu_threads.setAccessibleName('CPU 推理线程总预算')
        self.cpu_threads.setToolTip('CPU 推理线程在并行记录之间均分；解码与人脸检测会另用辅助线程')
        self.device_field(device_row, 'layers', '线程预算', self.cpu_threads, 1)
        device_layout.addWidget(device_fields)
        panel_layout.addWidget(device_card)
        self.experiment_model_selector = self.build_experiment_model_selector()
        panel_layout.addWidget(self.experiment_model_selector)
        panel_layout.addWidget(self.build_analysis_controls())

        panel_layout.addWidget(directory_card)

        self.data_stack = QStackedWidget()
        self.drop_zone = FolderDropZone()
        self.drop_zone.folderDropped.connect(self.load_directory)
        drop_layout = QVBoxLayout(self.drop_zone)
        drop_layout.setContentsMargins(20, 26, 20, 26)
        drop_layout.setSpacing(14)
        drop_layout.addStretch()
        drop_layout.addWidget(self.mark('folder', 40), alignment=Qt.AlignmentFlag.AlignHCenter)
        drop_layout.addWidget(label('选择或拖拽实验数据文件夹、ZIP 到此处', 'ProcessorDropTitle'),
                              alignment=Qt.AlignmentFlag.AlignHCenter)
        self.drop_choose_button = self.action('folder', '选择文件夹', self.choose_directory, primary=True)
        self.drop_choose_button.setObjectName('ProcessorFolderAction')
        self.drop_choose_button.setMinimumHeight(42)
        self.drop_zip_button = self.action('folder', '导入 ZIP', self.choose_zip, primary=True)
        self.drop_zip_button.setObjectName('ProcessorFolderAction')
        self.drop_zip_button.setMinimumHeight(42)
        source_actions = QHBoxLayout()
        source_actions.addStretch()
        source_actions.addWidget(self.drop_choose_button)
        source_actions.addWidget(self.drop_zip_button)
        self.drop_library_button = self.action('folder', '从数据中选择', lambda: self.choose_from_data('experiment'), primary=True)
        self.drop_library_button.setObjectName('ProcessorFolderAction')
        self.drop_library_button.setMinimumHeight(42)
        source_actions.addWidget(self.drop_library_button)
        source_actions.addStretch()
        drop_layout.addLayout(source_actions)
        drop_layout.addStretch()
        self.data_stack.addWidget(self.drop_zone)
        self.data_stack.setMinimumHeight(190)
        panel_layout.addWidget(self.data_stack, 1)

        actions = QHBoxLayout()
        self.action_row = actions
        actions.addStretch()
        self.select_all = button('全选待处理', lambda: self.set_checked(True), quiet=True)
        self.select_none = button('取消全选', lambda: self.set_checked(False), quiet=True)
        self.select_all.hide()
        self.select_none.hide()
        actions.addWidget(self.select_all)
        actions.addWidget(self.select_none)
        self.start_button = self.action('play', '开始处理', self.start_processing, primary=True)
        self.start_button.setObjectName('ProcessorStartAction')
        self.start_button.setMinimumSize(150, 44)
        self.start_button.setToolTip('处理筛选范围内的勾选记录，同一实验的两段可一起处理')
        self.pause_button = button('暂停', self.toggle_processing_pause)
        self.cancel_button = button('取消处理', self.cancel_processing)
        for control in (self.pause_button, self.cancel_button):
            control.hide()
            actions.addWidget(control)
        actions.addWidget(self.start_button)
        panel_layout.addLayout(actions)

        self.tabs = QTabWidget()
        self.record_table = self.make_table(['选择', '实验时间', '姓名', '编号', '方案', '状态', '原始 RGB', '实验阶段'])
        self.record_table.setToolTip('勾选已完成的记录可一起查看轨迹，也可按住 Ctrl 或 Shift 选择多行')
        self.record_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.record_table.setColumnWidth(0, 48)
        self.record_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.record_table.setColumnWidth(1, 112)
        self.record_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.record_table.setColumnWidth(7, 84)
        self.mapping_table = self.make_table(['姓名', '编号', '性别', '年龄', '数据 TXT', '信息JSON', '状态', '实验阶段'])
        self.mapping_table.setToolTip('按住 Ctrl 或 Shift 可选择多条记录一起查看轨迹')
        for column, width in ((0, 110), (1, 80), (2, 56), (3, 56), (6, 98), (7, 84)):
            self.mapping_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.mapping_table.setColumnWidth(column, width)
        self.tabs.addTab(self.record_table, '实验记录')
        self.tabs.addTab(self.mapping_table, '人员与文件')
        self.tabs.setTabIcon(0, processor_icon('list'))
        self.tabs.setTabIcon(1, processor_icon('users'))
        self.table_view = QWidget()
        table_layout = QVBoxLayout(self.table_view)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(6)
        self.record_filters = self.build_record_filters()
        table_layout.addWidget(self.record_filters)
        table_layout.addWidget(self.tabs, 1)
        self.data_stack.addWidget(self.table_view)
        self.record_table.itemChanged.connect(self.update_actions)
        self.record_table.itemSelectionChanged.connect(self.update_actions)
        self.record_table.itemDoubleClicked.connect(lambda _: self.show_capture_info())
        self.mapping_table.itemSelectionChanged.connect(self.update_actions)
        self.tabs.currentChanged.connect(self.apply_record_filters)
        progress_section = QVBoxLayout()
        progress_section.setSpacing(7)
        progress_heading = QHBoxLayout()
        progress_heading.setSpacing(12)
        self.progress_title = label('', 'ProcessorProgressTitle', wrap=True)
        self.progress_title.setTextFormat(Qt.TextFormat.PlainText)
        self.progress_title.setMinimumWidth(0)
        self.progress_percent = label('', 'ProcessorProgressValue')
        self.progress_percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.progress_percent.hide()
        self.progress = _ProgressTrack(self.progress_percent)
        self.progress.setRange(0, 100)
        self.progress_title.hide()
        self.progress.hide()
        progress_heading.addWidget(self.progress_title, 1)
        progress_heading.addWidget(self.progress_percent, alignment=Qt.AlignmentFlag.AlignTop)
        progress_section.addLayout(progress_heading)
        progress_section.addWidget(self.progress)
        panel_layout.addLayout(progress_section)
        self.selection_path = label('', 'ProcessorPath')
        self.selection_path.setTextFormat(Qt.TextFormat.PlainText)
        self.selection_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.selection_path.setFixedHeight(20)
        self.selection_path.setMinimumWidth(0)
        self.selection_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.selection_path.hide()
        panel_layout.addWidget(self.selection_path)
        self.result_actions = QWidget()
        self.result_actions.setObjectName('ProcessorResultsActions')
        self.result_layout = QHBoxLayout(self.result_actions)
        self.result_layout.setContentsMargins(0, 8, 0, 0)
        self.result_layout.setSpacing(8)
        self.result_tools = tools = QHBoxLayout()
        self.result_exports = exports = QHBoxLayout()
        self.result_layout.addLayout(tools, 1)
        self.result_layout.addLayout(exports)
        self.analysis_button = self.action('chart', '查看分析', self.view_experiment_analysis)
        self.open_data_button = self.action('file', '打开数据 TXT', lambda: self.open_selected('txt_path'))
        self.open_person_button = self.action('code', '打开信息JSON', lambda: self.open_selected('participant_json_path'))
        self.open_folder_button = self.action('folder', '打开记录文件夹', lambda: self.open_selected('path'))
        tools.addWidget(self.analysis_button)
        tools.addWidget(self.open_data_button)
        tools.addWidget(self.open_person_button)
        tools.addWidget(self.open_folder_button)
        tools.addStretch()
        self.report_button = self.action('download', '导出个人 PDF', self.export_person_pdf)
        self.export_button = self.action('download', '导出映射表', self.export_csv)
        exports.addStretch()
        exports.addWidget(self.report_button)
        exports.addWidget(self.export_button)
        center_layout.addWidget(self.result_actions)
        self.result_actions.hide()
        self.video_page = VideoProcessingPage(self.video_processing_options)
        self.page_stack.addWidget(self.video_page)
        self.test_page = TestDataProcessingPage(self.test_processing_options)
        self.page_stack.addWidget(self.test_page)
        self.test_page.library_requested.connect(lambda: self.choose_from_data('test'))
        self.test_page.source_selected.connect(self.remember_data_source)
        self.data_page = DataLibraryPage(self.data_catalog, self.open_library_entry)
        self.page_stack.addWidget(self.data_page)
        from processing_profile_ui import ProcessingProfilePage
        self.settings_page = ProcessingProfilePage(self.processing_profiles, self.profile_choice.currentData(),
            recycle_available=True, video_processing_enabled=self.video_processing_enabled, ui_font_size=self.ui_font_size)
        self.page_stack.addWidget(self.settings_page)
        self._settings_profiles_key = self.settings_profiles_key()
        self.settings_page.profiles_saved.connect(self.save_settings_profiles)
        self.settings_page.video_processing_toggled.connect(self.update_video_feature)
        self.settings_page.ui_font_size_changed.connect(self.set_ui_font_size)
        self.settings_page.recycle_requested.connect(self.open_recycle_bin)
        self.settings_page.model_settings.models_changed.connect(self.refresh_processing_models)
        self.about_page = self.build_about_page()
        self.page_stack.addWidget(self.about_page)
        self.data_page.busy_changed.connect(self.other_page_busy_changed)
        self.video_page.busy_changed.connect(self.other_page_busy_changed)
        self.test_page.busy_changed.connect(self.other_page_busy_changed)
        self.stats_panel = self.build_statistics()
        self._apply_reference_layout(layout, panel, panel_layout, center_layout)
        install_chrome(self)
        install_processor_theme(self)
        self._workspace_chrome(pages)
        apply_processor_font_size(self,self.ui_font_size)
        area = self.screen().availableGeometry()
        self.resize(min(1480, area.width() - 40), min(960, area.height() - 40))
        self.update_columns()
        self._preferences_ready = True
        for signal in (self.device_choice.currentIndexChanged, self.cpu_jobs.valueChanged,
                       self.cpu_threads.valueChanged):
            signal.connect(self.preferences_changed)
        self.update_device_controls()
        self.update_actions()
        QTimer.singleShot(0, self.refresh_hardware)

    def _apply_reference_layout(self, layout, old_panel, old_panel_layout, center_layout):
        """Reparent live controls into the desktop cards; retain their handlers."""
        layout.removeWidget(old_panel);old_panel.hide()
        self._legacy_experiment_panel=old_panel
        self.selection_path.setParent(self.main_scroll.widget());self.selection_path.hide()
        layout.removeWidget(self.workflow);self.workflow.hide()
        body=QWidget();self._experiment_body_layout=body_row=QHBoxLayout(body)
        body_row.setContentsMargins(0,0,0,0);body_row.setSpacing(14)
        left=QWidget();left_box=QVBoxLayout(left);left_box.setContentsMargins(0,0,0,0);left_box.setSpacing(14)
        body_row.addWidget(left,1);body_row.addWidget(self.stats_panel,0,Qt.AlignmentFlag.AlignTop)
        layout.addWidget(body);layout.addStretch()

        config=QWidget();config.setObjectName('ProcessorCard');config.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        box=QVBoxLayout(config);box.setContentsMargins(20,18,20,16);box.setSpacing(8)
        head=section_header('处理配置','sliders','自动保存')
        from processing_profile_ui import ToggleSwitch
        self.gpu_acceleration=ToggleSwitch();self.gpu_acceleration.setAccessibleName('GPU 加速')
        head.layout().addWidget(label('GPU 加速'));head.layout().addWidget(self.gpu_acceleration)
        self.gpu_acceleration.toggled.connect(self.toggle_gpu_acceleration)
        box.addWidget(head)
        grid=QGridLayout();grid.setHorizontalSpacing(12);grid.setVerticalSpacing(8)
        self.experiment_model_choice.setMaximumWidth(16777215)
        for row,col,title,control in ((0,0,'处理设备',self.device_choice),(0,1,'CPU 并行',self.cpu_jobs),
            (0,2,'线程预算',self.cpu_threads),(1,0,'处理模型',self.experiment_model_choice),
            (1,1,'处理方案',self.profile_choice),(1,2,'输出采样率',self.output_hz)):
            grid.addWidget(field_box(title,control),row,col)
        grid.setColumnStretch(0,2);grid.setColumnStretch(1,1);grid.setColumnStretch(2,1)
        self.cpu_jobs.setSuffix(' 核');self.cpu_threads.setSuffix(' 线程')
        box.addLayout(grid);box.addWidget(divider())
        period=QHBoxLayout();period.setSpacing(12)
        period.addWidget(self.mark('clock',17));period.addWidget(label('处理时段','ProcessorStatLabel'));period.addWidget(self.all_time)
        for editor in (self.analysis_start,self.analysis_end):editor.setMaximumWidth(160);period.addWidget(editor)
        period.addStretch();period.addWidget(label('时长','Muted'));period.addWidget(self.analysis_duration)
        self.analysis_duration.setMaximumWidth(94)
        self.analysis_slider.setFixedHeight(24)
        box.addLayout(period);box.addWidget(self.analysis_slider);left_box.addWidget(config)

        data=QWidget();data.setObjectName('ProcessorCard');data.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        data_box=QVBoxLayout(data);data_box.setContentsMargins(20,14,20,10);data_box.setSpacing(10)
        data_box.addWidget(section_header('数据来源','archive','本地工作区'))
        self.directory_card.setObjectName('WorkspaceSourceRow');self.directory_card.layout().setContentsMargins(0,0,0,0)
        self.directory_input.setPlaceholderText('选择实验数据文件夹或 ZIP')
        self.library_button.setText('从数据中选择');self.library_button.setIcon(processor_icon('database'))
        self.scan_button.setIcon(processor_icon('scan'));self.scan_button.setProperty('quiet',True)
        data_box.addWidget(self.directory_card);self.directory_card.show()
        self.tabs.blockSignals(True)
        self.tabs.removeTab(0)
        experiment_tab=QWidget();tab_box=QVBoxLayout(experiment_tab);tab_box.setContentsMargins(0,0,0,0);tab_box.setSpacing(0)
        tab_box.addWidget(self.record_filters);tab_box.addWidget(self.record_table)
        self.record_table.show()
        self.tabs.insertTab(0,experiment_tab,processor_icon('archive'),'实验记录');self.tabs.setCurrentIndex(0)
        self.tabs.blockSignals(False)
        self.data_stack.setFixedHeight(220)
        data_box.addWidget(self.data_stack,1)
        old_panel_layout.removeItem(self.action_row)
        self.action_row.insertWidget(0,self.count_label)
        self.count_label.setObjectName('Muted')
        self.start_button.setMinimumSize(128,40);self.select_all.setText('全选记录')
        data_box.addLayout(self.action_row)
        left_box.addWidget(data)
        self.record_table.verticalHeader().setDefaultSectionSize(42)
        self.mapping_table.verticalHeader().setDefaultSectionSize(42)
        self.record_table.setColumnWidth(0,30)

        result=QWidget();result.setObjectName('ProcessorCard');result.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        result_box=QVBoxLayout(result);result_box.setContentsMargins(20,10,20,10);result_box.setSpacing(6)
        result_header=QHBoxLayout();result_header.addWidget(self.mark('check',18))
        result_header.addWidget(label('处理结果','ProcessorHeading'));result_header.addWidget(self.progress_title,1);result_header.addWidget(self.progress_percent)
        result_box.addLayout(result_header);result_box.addWidget(self.progress)
        center_layout.removeWidget(self.result_actions);result_box.addWidget(self.result_actions)
        self.result_layout.setContentsMargins(0,0,0,0)
        self.open_data_button.setText('打开 TXT');self.open_person_button.setText('打开 JSON')
        left_box.addWidget(result);left_box.addStretch()
        self._reference_ready=True

    def _workspace_chrome(self, pages):
        bar=self._app_titlebar
        bar.parentWidget().layout().removeWidget(bar);pages.insertWidget(0,bar)
        bar.setFixedHeight(68);bar.setStyleSheet('TitleBar { background:white; border-bottom:1px solid #DDE7F5; }')
        row=bar.layout();row.setContentsMargins(24,0,10,0);row.setSpacing(14)
        for item in bar.findChildren(QLabel,options=Qt.FindChildOption.FindDirectChildrenOnly):item.hide()
        self.breadcrumb=label('眼动数据工作台  ›','WorkspaceBreadcrumb')
        self.current_page_label=label('实验处理','WorkspaceCurrentPage')
        row.insertWidget(0,self.breadcrumb);row.insertWidget(1,self.current_page_label)
        self.connection_badge=label('等待采集端','WorkspaceConnectionBadge')
        self.connection_badge.setFixedHeight(34)
        self.help_button=self.action('help','',self.show_about);self.help_button.setFixedSize(42,42);self.help_button.setAccessibleName('帮助与关于')
        row.insertWidget(row.count()-3,self.connection_badge);row.insertWidget(row.count()-3,self.help_button)
        self.statusBar().hide()
        self.workspace_footer=QWidget();self.workspace_footer.setObjectName('WorkspaceFooter')
        footer=QHBoxLayout(self.workspace_footer);footer.setContentsMargins(24,6,24,6);footer.setSpacing(12)
        self.footer_status=label('本地工作区已就绪','WorkspaceFieldLabel')
        footer.addWidget(self.footer_status,1)
        self.footer_allow=self.action('link','允许局域网接收',self.allow_lan_transfer,quiet=True)
        self.footer_allow.setMaximumHeight(30);self.footer_allow.setStyleSheet('min-height:26px; max-height:26px;')
        footer.addWidget(self.footer_allow)
        pages.addWidget(self.workspace_footer)
        self.statusBar().messageChanged.connect(lambda message:self.footer_status.setText(message or getattr(self,'_transfer_message','本地工作区已就绪')))

    def toggle_gpu_acceleration(self, enabled):
        target='cuda' if enabled else 'cpu'
        if enabled and not (self.hardware or {}).get('cuda_available'):
            self.gpu_acceleration.set_checked_immediately(False);return
        index=self.device_choice.findData(target)
        if index>=0:self.device_choice.setCurrentIndex(index)

    def update_connection_badges(self, message):
        self._transfer_message=message
        self.footer_status.setText(message)
        connected='USB已连接' in message
        title='采集端已连接' if connected else '正在接收数据' if '正在接收' in message else '接收服务已就绪' if '接收已开启' in message else '等待采集端'
        self.connection_badge.setText(('●  ' if connected else '○  ')+title)
        self.sidebar_connection.setText(title)
        self.sidebar_connection_dot.setStyleSheet('color:'+('#24BD8B' if connected else '#7089A8')+';')

    def start_transfer_service(self, *, data_root=None, adb_path=None):
        """Start only for the interactive app; self-checks and batch CLI stay offline."""
        if getattr(self, '_transfer', None) is not None:
            return
        from processor_transfer import ProcessorTransfer
        self._transfer_pending = []
        self._transfer = ProcessorTransfer(data_root=data_root, adb_path=adb_path)
        self.transfer_status = label('平板接收：正在开启')
        self.transfer_status.setAccessibleName('平板数据接收状态')
        self.statusBar().addWidget(self.transfer_status, 1)
        self.allow_transfer_button = button('允许局域网接收', self.allow_lan_transfer)
        self.allow_transfer_button.setAccessibleName('允许局域网接收')
        self.statusBar().addPermanentWidget(self.allow_transfer_button)
        self.transfer_status.setToolTip('通过USB或同一局域网发送ZIP。局域网连接需允许处理端通过Windows防火墙的专用网络；无需开放公网端口。')
        self._transfer_timer = QTimer(self)
        self._transfer_timer.setInterval(250)
        self._transfer_timer.timeout.connect(self._poll_transfer)
        try:
            self._transfer.start()
            task = CatalogSyncTask(self.data_catalog, self._transfer.root)
            _CATALOG_TASKS.add(task)
            task.failed.connect(lambda message: self.statusBar().showMessage('数据目录同步失败：' + message, 8000))
            task.finished.connect(self.refresh_data_library)
            task.finished.connect(lambda current=task: _CATALOG_TASKS.discard(current))
            task.start()
        except OSError as error:
            self.transfer_status.setText('平板接收未开启：' + str(error))
            self.transfer_status.setToolTip('请关闭重复运行的处理端，检查45872端口和数据目录写权限，然后重新打开程序。局域网还需允许Windows防火墙专用网络访问。\n' + str(error))
        self._transfer_timer.start()

    def allow_lan_transfer(self):
        """Only an explicit click requests the firewall helper's one UAC prompt."""
        import ctypes
        import subprocess
        import sys
        from app_paths import RESOURCE_ROOT
        if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
            QMessageBox.information(self, '允许局域网接收', '打包后的Windows处理端可在此授权。源码运行请在Windows防火墙允许当前程序的专用网络访问；USB连接无需此授权。')
            return
        program = Path(sys.executable).resolve()
        helper = next((path for path in (program.parent / 'tools/allow_capture_upload.ps1',
                                        RESOURCE_ROOT / 'tools/allow_capture_upload.ps1') if path.is_file()), None)
        if helper is None:
            QMessageBox.warning(self, '无法配置局域网接收', '未找到授权工具，请使用完整安装包，或在Windows防火墙中允许本程序的专用网络访问。USB仍可使用。')
            return
        arguments = subprocess.list2cmdline(['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(helper),
                                            '-Program', str(program)])
        execute = ctypes.windll.shell32.ShellExecuteW
        execute.restype = ctypes.c_void_p
        result = execute(None, 'runas', 'powershell.exe', arguments, str(program.parent), 0)
        if (result or 0) <= 32:
            QMessageBox.warning(self, '未完成局域网授权', '授权未启动或已取消。可重试，或使用已授权的USB连接。')
        else:
            self.transfer_status.setText('请完成系统授权，然后在平板重新搜索电脑；USB无需此授权')

    def stop_transfer_service(self):
        transfer = getattr(self, '_transfer', None)
        if transfer is not None:
            self._transfer_timer.stop()
            transfer.stop()

    def _poll_transfer(self):
        if self._closing:
            return
        for _ in range(1000):
            try:
                event = self._transfer.events.get_nowait()
            except queue.Empty:
                break
            kind = event['kind']
            if kind == 'received':
                try:
                    self.data_catalog.add(event['import_root'], source='upload', archive=event['archive'],
                        name=event.get('filename'), mode='mixed' if len(event['modes']) > 1 else event['modes'][0],
                        record_count=event['session_count'])
                    self.refresh_data_library()
                except Exception as error:
                    self.statusBar().showMessage('数据已接收，目录登记失败：' + str(error), 10000)
                # The safe importer stores each ZIP under uploads/imports/<sha>/p.
                # Scan their common parent so sequential uploads remain visible.
                aggregate = str(self._transfer.root / 'imports')
                for mode in event['modes']:
                    job = (aggregate, mode)
                    if job not in self._transfer_pending:
                        self._transfer_pending.append(job)
                self.transfer_status.setText(f"已接收 {event['session_count']} 条记录，等待扫描")
                self.transfer_status.setToolTip('原ZIP：' + event['archive'] + '\n处理目录：' + event['import_root'])
            elif kind == 'receiving':
                self.transfer_status.setText('正在接收平板数据：' + event['filename'])
            elif kind == 'importing':
                self.transfer_status.setText('平板数据：' + event['message'])
            elif kind == 'error':
                self.transfer_status.setText('平板接收：' + event['message'])
                self.transfer_status.setToolTip(event['message'] + '\n请检查USB调试授权；局域网请使用同一网络并允许Windows防火墙专用网络访问。')
            elif kind == 'status':
                self.transfer_status.setText(event['message'])
                self.transfer_status.setToolTip('接收目录：' + str(self._transfer.root)
                    + '\n局域网请使用同一网络，并点击“允许局域网接收”授权；USB无需防火墙授权。')
        self.update_connection_badges(self.transfer_status.text())
        if (self._transfer_pending and not self.busy and not self.video_page.busy
                and not self.test_page.busy and not self.data_page.busy):
            path, mode = self._transfer_pending.pop(0)
            if mode == 'test':
                self.show_page(2)
                self.test_page.set_directory(path)
            else:
                self.show_page(0)
                self.load_directory(path)
            self.transfer_status.setText('已接收，正在扫描；选择模型后可开始分析')

    @staticmethod
    def mark(symbol, size=20):
        icon = QLabel()
        icon.setPixmap(processor_icon(symbol, size=size).pixmap(size, size))
        icon.setFixedSize(size, size)
        return icon

    @staticmethod
    def action(symbol, title, callback, *, primary=False, quiet=False):
        action = button(title, callback, primary=primary, quiet=quiet)
        action.setIcon(processor_icon(symbol, color='#FFFFFF' if primary else '#245BFF'))
        action.setIconSize(QSize(17, 17))
        return action

    @classmethod
    def icon_heading(cls, symbol, title, size=20):
        heading = QHBoxLayout()
        heading.setSpacing(8)
        heading.addWidget(cls.mark(symbol, size))
        heading.addWidget(label(title, 'ProcessorHeading'))
        heading.addStretch()
        return heading

    @classmethod
    def device_field(cls, row, symbol, title, control, stretch):
        field = QVBoxLayout()
        field.setSpacing(4)
        field.addWidget(label(title, 'ProcessorHeading'))
        field.addWidget(control)
        row.addLayout(field, stretch)

    def build_sidebar(self):
        sidebar=QWidget();sidebar.setObjectName('ProcessorSidebar');sidebar.setFixedWidth(223)
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout=QVBoxLayout(sidebar);layout.setContentsMargins(0,0,0,18);layout.setSpacing(0)
        brand=QWidget();brand.setObjectName('WorkspaceBrand');brand.setFixedHeight(88)
        brand.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row=QHBoxLayout(brand);row.setContentsMargins(20,18,14,18);row.setSpacing(13)
        eye=WorkspaceEye();eye.setFixedSize(40,40);row.addWidget(eye)
        words=QVBoxLayout();words.setSpacing(4)
        words.addWidget(label('QAAS-Eyetracker','WorkspaceBrandTitle'))
        words.addWidget(label('眼动数据工作台','WorkspaceBrandSubtitle'));row.addLayout(words,1)
        layout.addWidget(brand)
        nav=QVBoxLayout();nav.setContentsMargins(12,24,12,0);nav.setSpacing(4)
        work=label('工作区','WorkspaceNavGroup');work.setContentsMargins(12,0,0,8);nav.addWidget(work)
        def action(symbol,title,callback):
            value=WorkspaceNavButton(title);value.clicked.connect(callback);value.setCheckable(True)
            value.setObjectName('ProcessorNav');value.setIcon(processor_icon(symbol,color='#A7C2DE',size=18));value.setIconSize(QSize(18,18))
            return value
        self.experiment_button=action('edit','实验处理',lambda:self.show_page(0))
        self.video_button=action('video','视频处理',lambda:self.show_page(1))
        self.test_button=action('edit','测试数据处理',lambda:self.show_page(2))
        self.data_button=action('database','数据管理',lambda:self.show_page(3))
        for control in (self.experiment_button,self.video_button,self.test_button,self.data_button):nav.addWidget(control)
        nav.addSpacing(18)
        system=label('系统','WorkspaceNavGroup');system.setContentsMargins(12,0,0,8);nav.addWidget(system)
        self.settings_button=action('sliders','设置',self.show_settings)
        self.about_button=action('info','关于',self.show_about)
        nav.addWidget(self.settings_button);nav.addWidget(self.about_button)
        layout.addLayout(nav);layout.addStretch()
        bottom=QWidget();bottom.setContentsMargins(0,0,0,0)
        foot=QVBoxLayout(bottom);foot.setContentsMargins(14,0,14,0);foot.setSpacing(14)
        connection=QWidget();connection.setObjectName('WorkspaceConnection');connection.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        connection_row=QHBoxLayout(connection);connection_row.setContentsMargins(12,14,12,14);connection_row.setSpacing(8)
        mark=QLabel();mark.setPixmap(processor_icon('activity',color='#89D7FF',size=18).pixmap(18,18));connection_row.addWidget(mark)
        self.sidebar_connection=label('等待采集端','WorkspaceConnectionText');connection_row.addWidget(self.sidebar_connection,1)
        self.sidebar_connection_dot=label('●');self.sidebar_connection_dot.setStyleSheet('color:#7089A8;');connection_row.addWidget(self.sidebar_connection_dot)
        foot.addWidget(connection)
        version=label('Eye Tracking Workspace v2.4.0','WorkspaceSidebarFooter');version.setAlignment(Qt.AlignmentFlag.AlignCenter);foot.addWidget(version)
        layout.addWidget(bottom)
        return sidebar

    def build_compact_navigation(self):
        self.compact_navigation = QWidget()
        row = QHBoxLayout(self.compact_navigation)
        row.setContentsMargins(10, 6, 0, 0)
        self.compact_experiment = self.action('flask', '实验处理', lambda: self.show_page(0))
        self.compact_video = self.action('play', '视频处理', lambda: self.show_page(1))
        self.compact_test = self.action('target', '测试数据处理', lambda: self.show_page(2))
        self.compact_data = self.action('folder', '数据', lambda: self.show_page(3))
        for action in (self.compact_experiment, self.compact_video, self.compact_test, self.compact_data):
            action.setObjectName('ProcessorCompactNav')
            action.setCheckable(True)
            row.addWidget(action)
        row.addStretch()
        self.compact_settings = self.action('settings', '设置', self.show_settings, quiet=True)
        self.compact_about = self.action('info', '关于', self.show_about, quiet=True)
        for action in (self.compact_settings, self.compact_about):
            action.setObjectName('ProcessorCompactNav')
            action.setCheckable(True)
        row.addWidget(self.compact_settings)
        row.addWidget(self.compact_about)
        return self.compact_navigation

    def show_page(self, index):
        if index == 1 and not self.video_processing_enabled:
            return
        if self.busy or self.video_page.busy or self.test_page.busy or self.data_page.busy:
            self.update_columns()
            return
        if index == 3:
            self.data_page.refresh()
        elif index == 4:
            key = self.settings_profiles_key()
            if key != self._settings_profiles_key:
                self.settings_page.reload(self.processing_profiles, self.profile_choice.currentData(),
                                          self.video_processing_enabled)
                self._settings_profiles_key = key
        self.page_stack.setCurrentIndex(index)
        self.update_columns()

    def video_processing_options(self):
        return dict(device=self.device_choice.currentData() or 'auto', cpu_threads=self.cpu_threads.value())

    def test_processing_options(self):
        return dict(self.video_processing_options(), profile=self.current_profile())

    def other_page_busy_changed(self, _):
        self.update_navigation(self.busy)

    def update_navigation(self, experiment_busy):
        active_index = self.page_stack.currentIndex()
        busy = experiment_busy or self.video_page.busy or self.test_page.busy or self.data_page.busy
        navigation = (
            (self.experiment_button, self.compact_experiment, 'edit'),
            (self.video_button, self.compact_video, 'video'),
            (self.test_button, self.compact_test, 'edit'),
            (self.data_button, self.compact_data, 'database'),
            (self.settings_button, self.compact_settings, 'sliders'),
            (self.about_button, self.compact_about, 'info'),
        )
        for index, (action, compact, symbol) in enumerate(navigation):
            visible = index != 1 or self.video_processing_enabled
            action.setVisible(visible)
            compact.setVisible(visible)
            active = index == active_index
            action.setChecked(active)
            action.setIcon(processor_icon(symbol, color='#A7E2FF' if active else '#ACC3DD'))
            compact.setChecked(active)
            action.setEnabled(active or not busy)
            compact.setEnabled(active or not busy)

    def build_workflow(self):
        steps = QWidget()
        steps.setObjectName('ProcessorWorkflow')
        row = QHBoxLayout(steps)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.workflow_buttons = []
        for number, title, detail, callback in (
                (1, '选择数据', '导入数据文件夹或 ZIP', self.choose_directory),
                (2, '参数设置', '配置处理方案与输出参数', lambda: self.profile_choice.setFocus()),
                (3, '开始处理', '批量处理并生成结果', self.start_processing)):
            step = QPushButton()
            step.setObjectName('ProcessorStep')
            step.setAccessibleName(title)
            step.setMinimumHeight(96)
            contents = QHBoxLayout(step)
            contents.setContentsMargins(14, 14, 12, 14)
            contents.setSpacing(12)
            number_label = label(str(number), 'ProcessorStepNumber')
            number_label.setFixedSize(50, 50)
            number_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            contents.addWidget(number_label)
            words = QVBoxLayout()
            words.setSpacing(5)
            words.addWidget(label(title, 'ProcessorStepTitle'))
            words.addWidget(label(detail, 'ProcessorStepDetail'))
            contents.addLayout(words, 1)
            for child in step.findChildren(QLabel):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            step.clicked.connect(callback)
            row.addWidget(step, 1)
            self.workflow_buttons.append(step)
        return steps

    def build_heading(self):
        hero=page_header('实验数据处理','配置处理参数，管理实验记录与分析结果')
        hero.title.setStyleSheet('font-size:26px;')
        self.subtitle=hero.subtitle;self.experiment_heading=hero
        self.count_label=label('0 条记录','Muted')
        return hero

    def build_statistics(self):
        panel=QWidget();panel.setObjectName('ProcessorStats');panel.setFixedWidth(280)
        layout=QVBoxLayout(panel);layout.setContentsMargins(0,0,0,0);layout.setSpacing(14)
        def card(title,symbol):
            item=QWidget();item.setObjectName('ProcessorSidebarCard');item.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            content=QVBoxLayout(item);content.setContentsMargins(18,16,18,18);content.setSpacing(7)
            content.addWidget(section_header(title,symbol));layout.addWidget(item)
            return content
        stats=card('处理统计','chart')
        self.pending_value=self.add_metric(stats,'file','待处理','0','条');stats.addWidget(divider())
        self.processing_value=self.add_metric(stats,'clock','处理中','0','条');stats.addWidget(divider())
        self.completed_value=self.add_metric(stats,'check','已完成','0','条')
        resource=card('计算资源','gpu')
        self.gpu_detail=label('正在检测处理设备','ProcessorStatDetail',wrap=True)
        self.gpu_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.gpu_value=self.add_metric(resource,'gpu','GPU 状态','检测中')
        self.gpu_value.setObjectName('ProcessorGpuState');resource.addWidget(self.gpu_detail);resource.addWidget(divider())
        self.jobs_value=self.add_metric(resource,'cpu','CPU 并行',str(self.cpu_jobs.value()),'核')
        self.thread_value=self.add_metric(resource,'activity','线程预算',str(self.cpu_threads.value()),'线程')
        output=card('本次输出','archive')
        self.output_records=self.add_metric(output,'file','实验记录','0','条');output.addWidget(divider())
        self.output_people=self.add_metric(output,'users','可导出人员','0','人');output.addWidget(divider())
        self.output_issues=self.add_metric(output,'scan','需检查','0','条')
        self.output_summary=label('等待处理记录','WorkspaceFieldLabel',wrap=True);output.addWidget(self.output_summary)
        layout.addStretch()
        return panel

    @classmethod
    def add_metric(cls, layout, symbol, title, value, unit='', *, detail=None):
        metric = QWidget()
        metric.setObjectName('ProcessorStatRow')
        row = QHBoxLayout(metric)
        row.setContentsMargins(8, 8, 8, 8)
        row.setSpacing(7)
        row.addWidget(cls.mark(symbol, 20))
        description = QVBoxLayout()
        description.setSpacing(1)
        description.addWidget(label(title, 'ProcessorStatLabel'))
        if detail is not None:
            description.addWidget(detail)
        row.addLayout(description, 1)
        number = label(value, 'ProcessorStatValue')
        number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(number)
        if unit:
            row.addWidget(label(unit, 'ProcessorStatDetail'))
        layout.addWidget(metric)
        return number

    def update_columns(self):
        show_sidebar = self.width() >= 990
        compact_height = self.height() < 650
        show_stats = self.width() >= 1180 and not compact_height and self.page_stack.currentIndex() == 0
        self.sidebar.setVisible(show_sidebar)
        self.compact_navigation.setVisible(not show_sidebar)
        self.stats_panel.setVisible(show_stats)
        self.update_result_layout()
        self.subtitle.setVisible(not compact_height)
        self.workflow.hide()
        if hasattr(self, "current_page_label"):
            self.workspace_footer.setVisible(self.page_stack.currentIndex() in (4,5))
            self._app_titlebar.setFixedHeight(60 if self.width()<1700 else 68)
            for header in self.findChildren(QWidget,"WorkspacePageHeader"):
                header.setMinimumHeight(52 if self.width()<1700 else 68)
            self.current_page_label.setText(("实验处理","视频处理","测试数据处理","数据管理","设置","关于")[self.page_stack.currentIndex()])
        if hasattr(self, '_about_layout'):
            self._about_layout.setDirection(QBoxLayout.Direction.TopToBottom if self.width()<1100 else QBoxLayout.Direction.LeftToRight)
        self.update_navigation(self.busy)

    def update_result_layout(self):
        columns = self.processor_columns
        margins = columns.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        if not self.sidebar.isHidden():
            available -= self.sidebar.width() + columns.spacing()
        if not self.stats_panel.isHidden():
            available -= self.stats_panel.width() + columns.spacing()
        required = (self.result_tools.minimumSize().width() + self.result_exports.minimumSize().width()
                    + self.result_layout.spacing())
        self.result_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if available < required else QBoxLayout.Direction.LeftToRight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'stats_panel'):
            self.update_columns()
            self.update_selection_path()

    def build_experiment_model_selector(self):
        bar = QWidget()
        bar.setObjectName('ProcessorFields')
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.experiment_model_choice = QComboBox()
        self.experiment_model_choice.setAccessibleName('实验处理模型')
        self.experiment_model_choice.setToolTip('换用其他模型时，需要保留正式采集视频和已启用的校准帧')
        self.experiment_model_choice.setMaximumWidth(390)
        self.refresh_experiment_models()
        heading = label('实验处理模型', 'ProcessorHeading')
        heading.setBuddy(self.experiment_model_choice)
        row.addWidget(heading)
        row.addWidget(self.experiment_model_choice, 1)
        row.addStretch()
        return bar

    def refresh_experiment_models(self):
        from model_runtime import DEFAULT_PROCESSING_MODEL_ID, experiment_models

        choices = experiment_models()
        self.experiment_model_names = dict(MODEL_NAMES) | dict(choices)
        selector = self.experiment_model_choice
        previous = selector.currentData()
        signals_blocked = selector.blockSignals(True)
        selector.clear()
        for model_id, name in choices:
            selector.addItem(name, model_id)
        index = selector.findData(previous)
        selector.setCurrentIndex(index if index >= 0 else selector.findData(DEFAULT_PROCESSING_MODEL_ID))
        selector.blockSignals(signals_blocked)

    def refresh_processing_models(self):
        self.refresh_experiment_models()
        self.video_page.refresh_models()
        self.test_page.refresh_models()

    def build_analysis_controls(self):
        from processing_profiles import load_profiles
        from processor_time_range import TimeEdit, TimeRangeSlider
        self.processing_profiles, selected = load_profiles(self.preferences_root)
        self._syncing_range = False
        card = QWidget()
        card.setObjectName('ProcessorFields')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        first = QHBoxLayout()
        first.addWidget(label('处理方案'))
        self.profile_choice = QComboBox()
        self.refresh_profiles(selected)
        first.addWidget(self.profile_choice, 1)
        first.addWidget(label('输出采样率'))
        self.output_hz = QDoubleSpinBox()
        self.output_hz.setRange(1, 1000)
        self.output_hz.setDecimals(3)
        self.output_hz.setSuffix(' Hz')
        self.output_hz.setValue(self.current_profile()['sampling_hz'])
        self.output_hz.setAccessibleName('输出采样率')
        first.addWidget(self.output_hz)
        self.profile_choice.currentIndexChanged.connect(self.profile_changed)
        layout.addLayout(first)
        self.all_time = QCheckBox('全部时段')
        self.all_time.setChecked(True)
        self.all_time.setAccessibleName('分析全部导入数据')
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.all_time)
        row.addStretch()
        row.addWidget(label('起点'))
        self.analysis_start = TimeEdit()
        self.analysis_start.setAccessibleName('分析起点，分秒')
        row.addWidget(self.analysis_start)
        row.addWidget(label('终点'))
        self.analysis_end = TimeEdit()
        self.analysis_end.setAccessibleName('分析终点，分秒')
        row.addWidget(self.analysis_end)
        row.addWidget(label('时长'))
        self.analysis_duration = TimeEdit()
        self.analysis_duration.setAccessibleName('分析时长，分秒')
        row.addWidget(self.analysis_duration)
        for editor in (self.analysis_start, self.analysis_end, self.analysis_duration):
            editor.setRange(0, 6_000_000)
            editor.setMinimumWidth(92)
            editor.setMaximumWidth(130)
            editor.setKeyboardTracking(False)
        self.analysis_slider = TimeRangeSlider()
        self.analysis_slider.setMaximum(720)
        self.analysis_slider.setRange(0, 480)
        self.analysis_end.setValue(480)
        self.analysis_duration.setValue(480)
        self.analysis_slider.rangeChanged.connect(self.set_analysis_interval)
        self.analysis_start.valueChanged.connect(lambda value: self.set_analysis_interval(
            min(value, self.analysis_slider.endValue() - .001), self.analysis_slider.endValue()))
        self.analysis_end.valueChanged.connect(lambda value: self.set_analysis_interval(
            self.analysis_slider.startValue(), max(value, self.analysis_slider.startValue() + .001)))
        self.analysis_duration.valueChanged.connect(lambda value: self.set_analysis_interval(
            self.analysis_slider.startValue(), self.analysis_slider.startValue() + max(.001, value)))
        self.all_time.toggled.connect(self.update_analysis_range)
        layout.addLayout(row)
        layout.addWidget(self.analysis_slider)
        self.update_analysis_range()
        return card

    def refresh_profiles(self, selected):
        self.profile_choice.blockSignals(True)
        self.profile_choice.clear()
        for profile in self.processing_profiles:
            self.profile_choice.addItem(profile['name'], profile['id'])
        self.profile_choice.setCurrentIndex(max(0, self.profile_choice.findData(selected)))
        self.profile_choice.blockSignals(False)

    def current_profile(self):
        import copy
        selected = self.profile_choice.currentData()
        return copy.deepcopy(next(item for item in self.processing_profiles if item['id'] == selected))

    def profile_changed(self):
        from processing_profiles import save_profiles
        self.output_hz.setValue(self.current_profile()['sampling_hz'])
        save_profiles(self.preferences_root, self.processing_profiles, self.profile_choice.currentData())

    def set_analysis_interval(self, start, end):
        if self._syncing_range:
            return
        self._syncing_range = True
        try:
            durations = [float(row.get('duration_s') or 0) for row in self.records]
            limit = max(durations) if durations and max(durations) > 0 else max(720., end)
            end = min(limit, max(.001, end))
            start = max(0., min(start, end - .001))
            self.analysis_slider.setMaximum(limit)
            self.analysis_slider.setRange(start, end)
            self.analysis_start.setValue(start)
            self.analysis_end.setValue(end)
            self.analysis_duration.setValue(end - start)
        finally:
            self._syncing_range = False

    def update_analysis_range(self):
        enabled = not self.all_time.isChecked() and not self.busy
        if self.all_time.isChecked():
            durations = [float(row.get('duration_s') or 0) for row in self.records]
            self.set_analysis_interval(0., max(durations) if durations and max(durations) > 0 else 480.)
        for field in (self.analysis_start, self.analysis_end, self.analysis_slider, self.analysis_duration):
            field.setEnabled(enabled)

    def show_settings(self):
        self.show_page(4)

    def settings_profiles_key(self):
        return json.dumps(self.processing_profiles, sort_keys=True), self.profile_choice.currentData()

    def update_video_feature(self, enabled):
        if not self.set_video_processing_enabled(enabled):
            control = self.settings_page.video_processing_switch
            control.set_checked_immediately(self.video_processing_enabled)

    def save_settings_profiles(self, profiles, selected):
        import copy
        from processing_profiles import save_profiles
        try:
            save_profiles(self.preferences_root, profiles, selected)
        except (OSError, ValueError) as error:
            self.show_error('实验设置未能保存：' + str(error))
            return
        self.processing_profiles = copy.deepcopy(profiles)
        self.refresh_profiles(selected)
        self.output_hz.setValue(self.current_profile()['sampling_hz'])
        self.settings_page.reload(self.processing_profiles, selected, self.video_processing_enabled)
        self._settings_profiles_key = self.settings_profiles_key()
        self.settings_page.status.setText('已保存')

    def open_recycle_bin(self):
        from processor_data_library import RemovedDataDialog
        if self.data_page.busy:
            return
        dialog = RemovedDataDialog(self.data_page.browser, self)
        dialog.exec()
        dialog.deleteLater()

    def show_about(self):
        self.show_page(5)

    def build_about_page(self):
        page=QWidget();page.setObjectName('ProcessorMain');page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer=QVBoxLayout(page);outer.setContentsMargins(24,24,24,24);outer.setSpacing(18)
        outer.addWidget(page_header('关于','QAAS-Eyetracker 眼动数据工作台'))
        row=QHBoxLayout();row.setSpacing(18)
        hero=AboutHero();hero.setMinimumHeight(500)
        contents=QVBoxLayout(hero);contents.setContentsMargins(48,44,48,44);contents.setSpacing(16)
        eye=WorkspaceEye();eye.setFixedSize(70,70);contents.addWidget(eye)
        contents.addSpacing(12);contents.addWidget(label('VERSION 2.4.0','WorkspaceAboutVersion'))
        contents.addWidget(label('QAAS-Eyetracker','WorkspaceAboutTitle'))
        contents.addWidget(label('数据处理工作台','WorkspaceAboutSubtitle'))
        contents.addSpacing(8);contents.addWidget(label('批量处理实验记录，查看注视点分布与回放。','WorkspaceAboutDescription',wrap=True))
        contents.addStretch()
        badges=QHBoxLayout();badges.setSpacing(12)
        for text in ('实验处理','注视分析','结果回放'):badges.addWidget(label(text,'WorkspaceAboutBadge'))
        badges.addStretch();contents.addLayout(badges)
        row.addWidget(hero,2)
        info=QWidget();info.setObjectName('ProcessorCard');info.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        info.setMinimumHeight(416)
        details=QVBoxLayout(info);details.setContentsMargins(24,30,24,26);details.setSpacing(18)
        for index,(title,value) in enumerate((('出版单位','浙江大学求是高等研究院'),('联系方式','arrowflash'),
                ('软件版本','QAAS-Eyetracker 2.4.0'),('运行环境','Windows 本地数据处理'))):
            if index:details.addWidget(divider())
            details.addWidget(label(title,'WorkspaceFieldLabel'))
            content=label(value,'WorkspaceAboutValue',wrap=True);content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            details.addWidget(content)
        row.addWidget(info,1,Qt.AlignmentFlag.AlignTop)
        outer.addLayout(row);outer.addStretch()
        self._about_layout=row
        return page

    @staticmethod
    def add_dialog_actions(layout, dialog, *, save=False):
        actions = QHBoxLayout()
        actions.addStretch()
        if save:
            actions.addWidget(button('取消', dialog.reject))
        actions.addWidget(button('保存' if save else '关闭', dialog.accept, primary=True))
        layout.addLayout(actions)

    @staticmethod
    def make_table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(44)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setWordWrap(False)
        return table

    @property
    def busy(self):
        return self._preflight_pending or (self.task is not None and self.task.isRunning())

    def refresh_hardware(self):
        if self._closing or self.busy or self.hardware_task is not None:
            return
        task = HardwareTask()
        self.hardware_task = task
        # Detection may outlive a closing window without destroying a running
        # QThread or blocking the UI while CUDA initializes.
        _HARDWARE_TASKS.add(task)
        task.done.connect(self.hardware_ready)
        task.failed.connect(self.hardware_failed)
        task.finished.connect(self.hardware_finished)
        task.finished.connect(lambda: _HARDWARE_TASKS.discard(task))
        task.finished.connect(task.deleteLater)
        self.set_gpu_stat('检测中')
        task.start()

    def hardware_ready(self, result):
        self.hardware = result
        cores = max(1, int(result.get('cpu_count') or os.cpu_count() or 1))
        self.cpu_threads.setMaximum(cores)
        devices = result.get('cuda_devices') or []
        if result.get('cuda_available'):
            names = '、'.join(item['name'] for item in devices if item.get('available', True))
            self.set_gpu_stat('可用', names, available=True)
        else:
            self.set_gpu_stat('不可用')
            self.gpu_value.setToolTip(str(result.get('cuda_reason') or '未检测到 NVIDIA GPU'))
        selected = self.device_choice.currentData()
        self.device_choice.blockSignals(True)
        self.device_choice.clear()
        for title, value in [('自动设备', 'auto'), ('CPU', 'cpu'), ('NVIDIA GPU', 'cuda')]:
            self.device_choice.addItem(title, value)
        for item in devices:
            suffix = '' if item.get('available', True) else '（不可用）'
            self.device_choice.addItem(f"GPU {item['index']}：{item['name']}{suffix}", item['device'])
        if self.device_choice.findData(selected) < 0:
            self.device_choice.addItem(str(selected) + '（不可用）', selected)
        self.device_choice.setCurrentIndex(self.device_choice.findData(selected))
        self.device_choice.blockSignals(False)
        self.update_device_controls()
        self.update_actions()

    def set_gpu_stat(self, state, detail='', *, available=False):
        self.gpu_value.setText(state)
        self.gpu_value.setToolTip(detail)
        self.gpu_value.setProperty('available', available)
        style = self.gpu_value.style()
        style.unpolish(self.gpu_value)
        style.polish(self.gpu_value)
        self.gpu_detail.setText(detail)
        self.gpu_detail.setToolTip(detail)
        self.gpu_detail.setVisible(bool(detail))

    def hardware_failed(self, reason):
        self.hardware_ready(dict(cpu_count=os.cpu_count() or 1, cuda_available=False,
                                 cuda_devices=[], cuda_reason=reason))

    def hardware_finished(self):
        self.hardware_task = None

    def preferences_changed(self, *_):
        self.update_device_controls()
        self.update_actions()
        if not self._preferences_ready:
            return
        from processing_hardware import load_preferences, save_preferences
        try:
            preferences = load_preferences(self.preferences_root)
            preferences.update(device=self.device_choice.currentData(), jobs=self.cpu_jobs.value(),
                               cpu_threads=self.cpu_threads.value(), video_processing_enabled=self.video_processing_enabled,
                               ui_font_size=self.ui_font_size)
            save_preferences(preferences, self.preferences_root)
        except (OSError, ValueError) as error:
            self.show_error('处理设置未能保存：' + str(error))

    def set_ui_font_size(self, size):
        size=max(11,min(18,int(size)))
        if size==self.ui_font_size:
            return True
        from processing_hardware import load_preferences, save_preferences
        try:
            preferences=load_preferences(self.preferences_root)
            preferences['ui_font_size']=size
            save_preferences(preferences,self.preferences_root)
        except (OSError, ValueError) as error:
            self.settings_page.set_ui_font_size(self.ui_font_size)
            self.show_error('界面字体设置未能保存：'+str(error))
            return False
        self.ui_font_size=size
        self.settings_page.set_ui_font_size(size)
        apply_processor_font_size(self,size)
        self.update_columns()
        return True

    def set_video_processing_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self.video_processing_enabled:
            return True
        if self.busy or self.video_page.busy or self.test_page.busy or self.data_page.busy:
            return False
        from processing_hardware import load_preferences, save_preferences
        try:
            preferences = load_preferences(self.preferences_root)
            preferences['video_processing_enabled'] = enabled
            save_preferences(preferences, self.preferences_root)
        except (OSError, ValueError) as error:
            self.show_error('额外功能设置未能保存：' + str(error))
            return False
        self.video_processing_enabled = enabled
        if self.settings_page.video_processing_switch.isChecked() != enabled:
            self.settings_page.video_processing_switch.set_checked_immediately(enabled)
        if not enabled and self.page_stack.currentIndex() == 1:
            self.page_stack.setCurrentIndex(0)
        self.update_columns()
        return True

    def selected_device_available(self):
        selected = self.device_choice.currentData() or 'auto'
        if not selected.startswith('cuda') or self.hardware is None:
            return True
        if not self.hardware.get('cuda_available'):
            return False
        if selected == 'cuda':
            return True
        return any(item['device'] == selected and item.get('available', True)
                   for item in self.hardware.get('cuda_devices', []))

    def choose_directory(self):
        chosen = choose_source_directory(self, self._source_initial())
        if chosen:
            self.load_directory(chosen)

    def choose_zip(self):
        chosen = choose_source_zip(self, self._source_initial())
        if chosen:
            self.load_directory(chosen)

    def scan_entered(self):
        if self.source_paths and not self._source_input_dirty:
            self.load_sources(self.source_paths)
            return
        if not self.directory_input.text().strip():
            self.choose_directory()
            return
        self.load_directory(self.directory_input.text().strip())

    def _source_initial(self):
        if self.source_paths and not self._source_input_dirty:
            return self.source_paths[0]
        return self.directory_input.text().strip() or str(DATA_ROOT)

    def _source_edited(self, _text):
        self._source_input_dirty = True
        self.directory_input.setToolTip('')

    def refresh_data_library(self):
        if not self._closing:
            self.data_page.refresh()

    def remember_data_source(self, path):
        path = Path(path).expanduser().resolve()
        if not (path.is_dir() or (path.is_file() and path.suffix.lower() == '.zip')):
            return
        transfer = getattr(self, '_transfer', None)
        if transfer is not None and transfer.root is not None and path == (transfer.root / 'imports').resolve():
            return
        try:
            if not any(os.path.normcase(entry.path) == os.path.normcase(str(path)) for entry in self.data_catalog.list_entries()):
                self.data_catalog.add(path)
                self.refresh_data_library()
        except Exception as error:
            self.statusBar().showMessage('数据目录登记失败：' + str(error), 8000)

    def choose_from_data(self, mode):
        if self.busy or self.video_page.busy or self.test_page.busy or self.data_page.busy:
            return
        picker = DataLibraryPicker(self.data_catalog, mode=mode, parent=self)
        picker.changed.connect(self.refresh_data_library)
        if picker.exec() == QDialog.DialogCode.Accepted and picker.selected_paths:
            if mode == 'test':
                self.show_page(2)
                self.test_page.set_sources(picker.selected_paths)
            else:
                self.show_page(0)
                self.load_sources(picker.selected_paths)
        picker.deleteLater()

    def open_library_entry(self, entry):
        if not entry.available or self.busy or self.video_page.busy or self.test_page.busy or self.data_page.busy:
            self.refresh_data_library()
            return
        mode = entry.mode
        if mode not in ('experiment', 'test'):
            prompt = QMessageBox(self)
            prompt.setWindowTitle('选择处理类型')
            prompt.setText('将所选数据载入哪个处理页面？')
            experiment = prompt.addButton('实验处理', QMessageBox.ButtonRole.AcceptRole)
            test = prompt.addButton('测试数据处理', QMessageBox.ButtonRole.AcceptRole)
            prompt.addButton('取消', QMessageBox.ButtonRole.RejectRole)
            prompt.exec()
            if prompt.clickedButton() not in (experiment, test):
                return
            mode = 'test' if prompt.clickedButton() is test else 'experiment'
        self.show_page(2 if mode == 'test' else 0)
        if mode == 'test':
            self.test_page.set_directory(entry.path)
        else:
            self.load_directory(entry.path)

    def load_directory(self, folder):
        self.load_sources([folder])

    def load_sources(self, sources):
        if self.busy:
            return
        from processor_sources import normalize_sources, source_caption

        try:
            paths = normalize_sources(sources)
        except (OSError, ValueError) as error:
            self.show_error(str(error))
            return
        for path in paths:
            self.remember_data_source(path)
        self.source_paths = paths
        self._source_input_dirty = False
        self.directory = Path(paths[0])
        self.directory_input.setText(source_caption(paths))
        self.directory_input.setToolTip('\n'.join(paths))
        self.show_records([])
        self.progress_title.setText('正在读取所选数据' if len(paths) > 1 else
                                   '正在导入 ZIP' if self.directory.suffix.lower() == '.zip' else '正在扫描实验记录')
        self.progress_title.show()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.task = ScanTask(paths)
        self.task.progress.connect(self.scan_progress)
        self.task.done.connect(self.show_records)
        self.task.failed.connect(self.show_error)
        self.task.finished.connect(self.task_finished)
        self.set_busy(True)
        self.task.start()

    def scan_progress(self, percent, message):
        self.progress_title.setText(message)
        if percent < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(percent)

    def show_records(self, records):
        self.records = list(records)
        self.all_time.setChecked(True)
        self.update_analysis_range()
        self.refresh_record_filters(preserve=False)
        self.populate_tables()
        self.set_checked(True)
        self.progress_title.setText('扫描完成' if records else '未找到实验记录')
        self.progress.setRange(0, 100)
        self.progress.setValue(100)

    def build_record_filters(self):
        filters = QWidget()
        layout = QHBoxLayout(filters)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.model_filter = QComboBox()
        self.person_filter = QComboBox()
        self.scheme_filter = QComboBox()
        for selector, caption, default in (
                (self.model_filter, '模型', '全部模型'),
                (self.person_filter, '人员', '全部人员'),
                (self.scheme_filter, '方案', '全部方案')):
            title = label(caption)
            title.setBuddy(selector)
            selector.setAccessibleName(caption + '筛选')
            selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            selector.setMinimumContentsLength(7)
            selector.addItem(default, None)
            selector.currentIndexChanged.connect(self.apply_record_filters)
            layout.addWidget(title)
            layout.addWidget(selector, 1)
        self.clear_filters = button('清除筛选', self.reset_record_filters, quiet=True)
        layout.addWidget(self.clear_filters)
        return filters

    def refresh_record_filters(self, *, preserve=True):
        models = {}
        people = {}
        schemes = {}
        unprocessed = False
        for row in self.records:
            row_models = _analysis_models(row)
            models.update((key, self.experiment_model_names.get(key, name)) for key, name in row_models.items())
            unprocessed |= not row_models
            person, name = _record_person(row)
            if person not in people or row.get('name'):
                people[person] = name
            scheme = _record_scheme(row)
            schemes[scheme] = scheme
        for selector, options in ((self.model_filter, models), (self.person_filter, people),
                                  (self.scheme_filter, schemes)):
            previous, previous_label = selector.currentData(), selector.currentText()
            default = selector.itemText(0)
            blocked = selector.blockSignals(True)
            selector.clear()
            selector.addItem(default, None)
            if selector is self.model_filter and unprocessed:
                selector.addItem('未生成结果', _NO_ANALYSIS_MODEL)
            for key, name in sorted(options.items(), key=lambda item: item[1].casefold()):
                selector.addItem(text(name), key)
            if preserve and previous is not None:
                if selector.findData(previous) < 0:
                    selector.addItem(previous_label, previous)
                selector.setCurrentIndex(selector.findData(previous))
            selector.blockSignals(blocked)

    def reset_record_filters(self):
        for selector in (self.model_filter, self.person_filter, self.scheme_filter):
            blocked = selector.blockSignals(True)
            selector.setCurrentIndex(0)
            selector.blockSignals(blocked)
        self.apply_record_filters()

    def apply_record_filters(self, *_):
        model = self.model_filter.currentData()
        person = self.person_filter.currentData()
        scheme = self.scheme_filter.currentData()
        active = any(value is not None for value in (model, person, scheme))
        table = self.record_table
        blocked = table.blockSignals(True)
        matches = []
        for index, row in enumerate(self.records):
            row_models = _analysis_models(row) if model is not None else ()
            matches_model = (not row_models if model == _NO_ANALYSIS_MODEL else model in row_models)
            visible = ((model is None or matches_model) and (person is None or person == _record_person(row)[0])
                       and (scheme is None or scheme == _record_scheme(row)))
            table.setRowHidden(index, not visible)
            if visible:
                matches.append(index)
        if table.currentRow() not in matches:
            table.clearSelection()
            if matches:
                table.selectRow(matches[0])
            else:
                table.setCurrentCell(-1, -1)
        table.blockSignals(blocked)
        on_experiments = self.tabs.currentIndex() == 0
        self.record_filters.setVisible(on_experiments)
        self.clear_filters.setEnabled(active)
        if active and on_experiments:
            self.count_label.setText(f'{len(matches)} / {len(self.records)} 条记录')
        else:
            self.count_label.setText(f'{len(self.records)} 条记录')
        self.update_actions()

    def populate_tables(self):
        selected = self.selected_record()
        selected_path = selected.get('path') if selected else None
        checked_paths = {self.record_table.item(index, 0).data(Qt.ItemDataRole.UserRole)
                         for index in range(self.record_table.rowCount())
                         if self.record_table.item(index, 0) is not None
                         and self.record_table.item(index, 0).checkState() == Qt.CheckState.Checked}
        self.record_table.blockSignals(True)
        self.mapping_table.blockSignals(True)
        self.record_table.setRowCount(len(self.records))
        self.mapping_records = [row for row in self.records if row.get('complete')
                                and row.get('txt_path') and self.information_path(row).is_file()]
        self.mapping_table.setRowCount(len(self.mapping_records))
        selected_index = 0
        for index, row in enumerate(self.records):
            check = QTableWidgetItem()
            check.setData(Qt.ItemDataRole.UserRole, row['path'])
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Checked if row['path'] in checked_paths else Qt.CheckState.Unchecked)
            if not (row.get('processable') or row.get('complete')):
                check.setFlags(Qt.ItemFlag.ItemIsSelectable)
            self.record_table.setItem(index, 0, check)
            created = row.get('created', '').replace('T', ' ')[:19]
            short_time = created[5:16] if len(created) >= 16 and created[4:5] == '-' else created
            values = [short_time, row.get('name'), row.get('participant_id'),
                      row.get('scheme_name'), row.get('status'), '已保留' if row.get('has_raw') else '未保留',
                      segment_label(row)]
            for column, value in enumerate(values, 1):
                item = QTableWidgetItem(text(value))
                tooltip = created if column == 1 else row.get('error') if column == 5 and row.get('error') else value
                item.setToolTip(text(tooltip))
                self.record_table.setItem(index, column, item)
            if row['path'] == selected_path:
                selected_index = index
        mapping_index = 0
        for index, row in enumerate(self.mapping_records):
            information = self.information_path(row)
            mapping = [row.get('name'), row.get('participant_id'), row.get('sex'), row.get('age'),
                       Path(row['txt_path']).name, information.name, row.get('status'), segment_label(row)]
            for column, value in enumerate(mapping):
                item = QTableWidgetItem(text(value))
                item.setData(Qt.ItemDataRole.UserRole, row['path'])
                tooltip = (row.get('txt_path') if column == 4 else str(information) if column == 5
                           else row.get('error') if column == 6 and row.get('error') else value)
                item.setToolTip(text(tooltip))
                self.mapping_table.setItem(index, column, item)
            if row['path'] == selected_path:
                mapping_index = index
        if self.records:
            self.record_table.selectRow(selected_index)
        if self.mapping_records:
            self.mapping_table.selectRow(mapping_index)
        self.record_table.blockSignals(False)
        self.mapping_table.blockSignals(False)
        complete = sum(row.get('complete', False) for row in self.records)
        pending = sum(bool(row.get('processable') and not row.get('complete')) for row in self.records)
        self.pending_value.setText(str(pending))
        self.completed_value.setText(str(complete))
        self.directory_card.show()
        self.output_records.setText(str(complete))
        self.output_people.setText(str(len({row.get("participant_id") or row.get("name") or row["path"] for row in self.records if row.get("complete")})))
        self.output_issues.setText(str(sum(bool(row.get("error")) for row in self.records)))
        self.output_summary.setText("全部记录处理完成" if self.records and complete==len(self.records) else "等待处理记录")
        self.data_stack.setCurrentWidget(self.table_view if self.records else self.drop_zone)
        self.select_all.setVisible(bool(self.records))
        self.select_none.setVisible(bool(self.records))
        self.result_actions.setVisible(bool(self.mapping_records) or any(_analysis_models(row) for row in self.records))
        self.apply_record_filters()

    def selected_record(self):
        table = self.mapping_table if self.tabs.currentIndex() == 1 else self.record_table
        index = table.currentRow()
        item = table.item(index, 0) if index >= 0 and not table.isRowHidden(index) else None
        path = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return next((row for row in self.records if row['path'] == path), None)

    def visible_experiments(self):
        return ((index, row) for index, row in enumerate(self.records) if not self.record_table.isRowHidden(index))

    def selected_folders(self):
        return [row['path'] for index, row in self.visible_experiments()
                if row.get('processable') and self.record_table.item(index, 0).checkState() == Qt.CheckState.Checked]

    def visual_folders(self):
        selected = []
        if self.tabs.currentIndex() == 0:
            selected = [row for index, row in self.visible_experiments() if row.get('complete')
                        and self.record_table.item(index, 0).checkState() == Qt.CheckState.Checked]
            table, records = self.record_table, self.records
        else:
            table, records = self.mapping_table, self.mapping_records
        if not selected:
            indices = sorted(index.row() for index in table.selectionModel().selectedRows())
            selected = [records[index] for index in indices if not table.isRowHidden(index) and records[index].get('complete')]
        candidates = (row for _, row in self.visible_experiments()) if table is self.record_table else self.records
        paired = _include_paired_records(selected, (row for row in candidates if row.get('complete')),
                                         same_model=True)
        return [row.get('analysis_path') or row['path'] for row in paired]

    def set_checked(self, checked):
        blocked = self.record_table.blockSignals(True)
        for index, row in self.visible_experiments():
            if row.get('processable') or (not checked and row.get('complete')):
                self.record_table.item(index, 0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.record_table.blockSignals(blocked)
        self.update_actions()

    def pdf_records(self):
        """Keep acquisition identities until the export model has been chosen."""
        selected = []
        if self.tabs.currentIndex() == 0:
            table, records = self.record_table, self.records
            selected = [row for index, row in self.visible_experiments() if _analysis_models(row)
                        and table.item(index, 0).checkState() == Qt.CheckState.Checked]
        else:
            table, records = self.mapping_table, self.mapping_records
        if not selected:
            selected = [records[index.row()] for index in table.selectionModel().selectedRows()
                        if not table.isRowHidden(index.row()) and _analysis_models(records[index.row()])]
        return _include_paired_records(selected, self.records)

    def update_actions(self, *_):
        if not hasattr(self, 'open_data_button'):
            return
        row = self.selected_record() or {}
        self.update_result_layout()
        self.analysis_button.setEnabled(any(_analysis_models(row) for row in self.records) and not self.busy)
        self.report_button.setEnabled(bool(self.pdf_records()) and not self.busy)
        self.open_data_button.setEnabled(bool(row.get('txt_path')))
        self.open_person_button.setEnabled(bool(row.get('path')) and self.information_path(row).is_file())
        self.open_folder_button.setEnabled(bool(row.get('path')))
        self.export_button.setEnabled(bool(self.mapping_records) and not self.busy)
        self.start_button.setEnabled(bool(self.selected_folders()) and not self.busy and self.selected_device_available())
        self.workflow_buttons[2].setEnabled(self.start_button.isEnabled())
        path = row.get('path', '')
        self.selection_path.setToolTip(path)
        self.selection_path.hide()
        self.update_selection_path()

    def update_selection_path(self):
        path = self.selection_path.toolTip()
        self.selection_path.setText(self.selection_path.fontMetrics().elidedText(
            path, Qt.TextElideMode.ElideMiddle, max(20, self.selection_path.width())))

    def set_busy(self, busy):
        for control in (self.choose_button, self.zip_button, self.library_button, self.scan_button, self.directory_input,
                        self.select_all, self.select_none, self.start_button, self.export_button, self.report_button,
                        self.analysis_button, self.device_choice, self.settings_button, self.compact_settings,
                        self.profile_choice, self.output_hz, self.experiment_model_choice, self.all_time):
            control.setEnabled(not busy)
        for control in (self.drop_zone, self.drop_choose_button, self.drop_zip_button, self.drop_library_button, *self.workflow_buttons[:2]):
            control.setEnabled(not busy)
        self.update_device_controls()
        self.update_analysis_range()
        for control in (self.analysis_start, self.analysis_end, self.analysis_duration, self.analysis_slider):
            control.setEnabled(not busy and not self.all_time.isChecked())
        self.workflow_buttons[2].setEnabled(not busy and self.start_button.isEnabled())
        self.record_table.setEnabled(not busy)
        self.record_filters.setEnabled(not busy)
        processing = busy and isinstance(self.task, BatchTask)
        self.pause_button.setVisible(processing)
        self.pause_button.setEnabled(processing)
        self.pause_button.setText('暂停')
        self.cancel_button.setVisible(processing or self._preflight_pending)
        self.cancel_button.setEnabled(processing or self._preflight_pending)
        self.update_navigation(busy)

    def update_device_controls(self):
        selected = self.device_choice.currentData() or 'auto'
        gpu = selected.startswith('cuda') or (selected == 'auto' and bool((self.hardware or {}).get('cuda_available')))
        enabled = self.device_choice.isEnabled() and not gpu
        self.cpu_jobs.setEnabled(enabled)
        self.cpu_threads.setEnabled(enabled)
        self.thread_value.setText(str(self.cpu_threads.value()))
        self.jobs_value.setText(str(self.cpu_jobs.value()))
        if hasattr(self,"gpu_acceleration"):
            available=bool((self.hardware or {}).get("cuda_available"))
            self.gpu_acceleration.setEnabled(available and not self.busy)
            self.gpu_acceleration.set_checked_immediately(available and self.device_choice.currentData()!= "cpu")

    def start_processing(self):
        if self.busy or self.video_page.busy or self.test_page.busy or self.data_page.busy:
            return
        checked_paths = set(self.selected_folders())
        if not checked_paths:
            return
        start = None if self.all_time.isChecked() else self.analysis_slider.startValue()
        end = None if start is None else self.analysis_slider.endValue()
        selected = [row for row in self.records if row['path'] in checked_paths]
        available = (row for _, row in self.visible_experiments() if row.get('has_raw') and row.get('processable')
                     and row.get('duration_s', 0) > (start or 0))
        selected = _include_paired_records(selected, available)
        profile = self.current_profile()
        profile['sampling_hz'] = self.output_hz.value()
        self._pending_processing = dict(
            device=self.device_choice.currentData(),
            jobs=self.cpu_jobs.value(), cpu_threads=self.cpu_threads.value(), profile=profile,
            start_s=start, end_s=end, model_id=self.experiment_model_choice.currentData())
        from duplicate_analysis_ui import AnalysisPreflightTask

        self._preflight_pending = True
        self._preflight_cancelled = False
        self.task = AnalysisPreflightTask(selected, self._pending_processing['model_id'], self)
        self.task.finished.connect(self.analysis_preflight_finished)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.progress_title.setText('正在检查已有分析结果')
        self.progress_title.show()
        self.set_busy(True)
        self.workflow_buttons[2].setEnabled(False)
        self.task.start()

    def analysis_preflight_finished(self):
        from duplicate_analysis_ui import DuplicateAnalysisDialog, record_key

        task = self.task
        records, duplicates, error = task.records, task.duplicates, task.error
        self.task = None
        task.deleteLater()
        if self._preflight_cancelled:
            self.progress_title.setText('已取消处理')
            self.task_finished()
            return
        if error:
            self.show_error('检查已有分析结果失败：' + error)
            self.task = None
            self.task_finished()
            return
        if duplicates:
            dialog = DuplicateAnalysisDialog(
                duplicates, self.experiment_model_names, self,
                unprocessed_count=len(records) - len(duplicates))
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            selected = {record_key(path) for path in dialog.selected_paths()} if accepted else set()
            dialog.deleteLater()
            if not accepted:
                self.progress_title.setText('已取消处理')
                self.task = None
                self.task_finished()
                return
            duplicate_paths = {record_key(row['path']) for row in duplicates}
            records = [row for row in records if record_key(row['path']) not in duplicate_paths
                       or record_key(row['path']) in selected]
        folders = [row['path'] for row in records]
        if not folders:
            self.progress_title.setText('已跳过已有分析结果的记录')
            self.task = None
            self.task_finished()
            return
        self._active_folders = folders
        self._finished_folders.clear()
        self._preflight_pending = False
        self.task = BatchTask(folders, **self._pending_processing)
        self.task.progress.connect(self.on_progress)
        self.task.record_done.connect(self.record_finished)
        self.task.done.connect(self.batch_finished)
        self.task.failed.connect(self.show_error)
        self.task.finished.connect(self.task_finished)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()
        self.progress_title.setText(f'开始处理 {len(folders)} 段记录')
        self.progress_title.show()
        self.set_busy(True)
        self.workflow_buttons[2].setEnabled(False)
        self.task.start()

    def toggle_processing_pause(self):
        if not isinstance(self.task, BatchTask) or not self.busy or self.task.control.is_cancelled():
            return
        paused = not self.task.control.is_paused()
        self.task.control.set_paused(paused)
        self.pause_button.setText('继续' if paused else '暂停')
        self.progress_title.setText('已暂停' if paused else '正在继续处理')
        self.update_processing_count()

    def cancel_processing(self):
        if self._preflight_pending:
            self._preflight_cancelled = True
            self.cancel_button.setEnabled(False)
            self.progress_title.setText('正在取消检查')
        elif isinstance(self.task, BatchTask) and self.busy:
            self.task.control.cancel()
            self.pause_button.setEnabled(False)
            self.cancel_button.setEnabled(False)
            self.progress_title.setText('正在取消并清理未完成的结果')
            self.update_processing_count()

    def on_progress(self, percent, message):
        if isinstance(self.task, BatchTask) and (self.task.control.is_paused() or self.task.control.is_cancelled()):
            return
        self.progress.setValue(percent)
        self.progress_title.setText(text(message))
        self.update_processing_count()

    def update_processing_count(self):
        active = 0
        if (isinstance(self.task, BatchTask) and self.busy and not self.task.control.is_paused()
                and not self.task.control.is_cancelled()):
            remaining = len(self._active_folders) - len(self._finished_folders)
            device = self.device_choice.currentData() or 'auto'
            gpu = device.startswith('cuda') or (device == 'auto' and bool((self.hardware or {}).get('cuda_available')))
            from processing_hardware import plan_execution
            jobs = 1 if gpu else plan_execution('cpu', min(self.cpu_jobs.value(), max(1, len(self._active_folders))),
                                               self.cpu_threads.value())['jobs']
            active = min(max(0, remaining), jobs)
        self.processing_value.setText(str(active))

    def record_finished(self, updated):
        self._finished_folders.add(updated['path'])
        self.records = [row | updated | {'analysis_models': _analysis_models(row)}
                        if row['path'] == updated['path'] else row for row in self.records]
        self.refresh_record_filters()
        self.populate_tables()
        self.update_processing_count()

    def batch_finished(self, rows):
        failures = sum(row.get('status') in ('处理失败', '无有效坐标') for row in rows)
        cancelled = self.task.control.is_cancelled()
        stopped = cancelled or len(rows) < len(self._active_folders)
        message = (f"{'已取消' if cancelled else '已停止' if stopped else '处理结束'}"
                   f"    已完成 {len(rows) - failures} 条    需检查 {failures} 条")
        if self.task.report_error:
            message += f'    PDF 生成失败：{self.task.report_error}'
        elif self.task.report_count:
            message += f'    已保存 {self.task.report_count} 份个人 PDF'
        self.progress_title.setText(message)
        if not stopped:
            self.progress.setValue(100)

    def task_finished(self):
        self._preflight_pending = False
        self._preflight_cancelled = False
        if self.progress.maximum() == self.progress.minimum():
            self.progress.hide()
        self.progress.setRange(0, 100)
        self.set_busy(False)
        self.update_actions()
        self.processing_value.setText('0')

    def show_error(self, message):
        self.progress_title.setText(text(message))
        self.progress_title.show()

    @staticmethod
    def information_path(row):
        """New and legacy records both expose their original information JSON."""
        folder = Path(row.get('analysis_path') or row.get('path') or '')
        expected = folder / 'session.json'
        supplied = row.get('participant_json_path')
        if supplied:
            candidate = Path(supplied)
            if not candidate.is_absolute():
                candidate = folder / candidate
            if candidate.resolve() == expected.resolve():
                return candidate
        return expected

    def open_selected(self, key):
        row = self.selected_record() or {}
        path = self.information_path(row) if key == 'participant_json_path' and row.get('path') else row.get(key)
        if path and Path(path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def view_experiment_analysis(self):
        if self.busy or not self.records:
            return
        from experiment_browser_ui import ExperimentResultBrowser

        dialog = ExperimentResultBrowser(self.records, self, initial=self.selected_record(),
                                         stft_window_s=self.current_profile()['stft_window_s'])
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def export_person_pdf(self):
        records = self.pdf_records()
        if self.busy or not records:
            return
        from experiment_browser_ui import PersonReportSelectionDialog

        preferred = self.model_filter.currentData() or (self.selected_record() or {}).get('model_id')
        selector = PersonReportSelectionDialog(records, self, initial_model=preferred)
        try:
            if selector.exec() != QDialog.DialogCode.Accepted:
                return
            folders = selector.selected_folders()
            model_id = selector.model.currentData()
        finally:
            selector.deleteLater()
        if not folders or not model_id:
            return
        destination = QFileDialog.getExistingDirectory(
            self, '选择个人 PDF 保存文件夹', str(folders[0]))
        if destination:
            from experiment_additional_ui import PersonReportDialog
            dialog = PersonReportDialog(folders, destination, self, model_id=model_id,
                                        stft_window_s=self.current_profile()['stft_window_s'])
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()

    def show_capture_info(self):
        row = self.selected_record()
        if not row:
            return
        try:
            meta = json.loads((Path(row['path']) / 'session.json').read_text(encoding='utf-8-sig'))
            cfg = meta.get('config') or {}
            camera = (meta.get('acquisition_environment') or {}).get('camera') or {}
            calibration = meta.get('calibration') or {}
            values = []
            if 'experiment_session_id' in row:
                values.append(('实验编号', row['experiment_session_id']))
            values.append(('实验阶段', segment_label(row)))
            acquisition_model = meta.get('model_id', '—')
            values.append(('采集模型', self.experiment_model_names.get(acquisition_model, acquisition_model)))
            analysis_model = row.get('model_id')
            if row.get('complete') and analysis_model and analysis_model != acquisition_model:
                values.append(('处理模型', self.experiment_model_names.get(analysis_model, analysis_model)))
            values.extend([('屏幕分辨率', f"{cfg.get('physical_width', '—')} × {cfg.get('physical_height', '—')} px"),
                      ('逻辑分辨率', f"{cfg.get('logical_width', '—')} × {cfg.get('logical_height', '—')} px"),
                      ('DPI 缩放', cfg.get('dpr', '—')),
                      ('屏幕尺寸', f"{cfg.get('screen_width_mm', '—')} × {cfg.get('screen_height_mm', '—')} mm"),
                      ('相机编号', cfg.get('camera_index', '—')),
                      ('相机画面', f"{camera.get('actual_width', '—')} × {camera.get('actual_height', '—')} px"),
                      ('校准点数', calibration.get('target_count', cfg.get('calibration_points', 0))),
                      ('校准状态', {'pending': '待离线校准', 'incomplete': '校准采集未完成',
                                    'complete': '已完成'}.get(calibration.get('status'),
                                    '未启用' if not calibration.get('target_count') else '已保存')),
                      ('记录位置', row['path'])])
            dialog = QDialog(self)
            dialog.setWindowTitle('采集信息')
            dialog.resize(min(560, self.width() - 60), min(480, self.height() - 60))
            dialog.setMinimumSize(400, 330)
            layout = QVBoxLayout(dialog)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            content = QWidget()
            form = QFormLayout(content)
            form.setVerticalSpacing(14)
            for name, value in values:
                field = label(text(value), wrap=True)
                field.setTextFormat(Qt.TextFormat.PlainText)
                field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                form.addRow(name, field)
            scroll.setWidget(content)
            layout.addWidget(scroll, 1)
            layout.addWidget(button('关闭', dialog.accept))
            dialog.exec()
        except (OSError, ValueError, TypeError) as error:
            self.show_error(str(error))

    def export_csv(self):
        if self.busy or not self.mapping_records:
            return
        root = self.directory if self.directory and self.directory.is_dir() else DATA_ROOT
        destination, _ = QFileDialog.getSaveFileName(self, '导出人员与文件映射表', str(root / '人员与实验数据映射.csv'), 'CSV (*.csv)')
        if destination:
            try:
                export_mapping(self.mapping_records, destination)
                self.progress_title.setText('映射表已保存')
                self.progress_title.show()
            except OSError as error:
                QMessageBox.warning(self, '无法保存', str(error))

    def closeEvent(self, event):
        if self.data_page.busy:
            QMessageBox.information(self, "正在处理数据文件", "请等待移除或恢复完成后再关闭程序。")
            event.ignore()
            return
        for page in (self.video_page, self.test_page):
            if page.busy:
                page.request_stop()
                event.ignore()
                return
        if self.busy:
            self.cancel_processing()
            self.progress_title.setText('请等待处理停止后关闭')
            self.progress_title.show()
            event.ignore()
            return
        self._closing = True
        self.stop_transfer_service()
        event.accept()
