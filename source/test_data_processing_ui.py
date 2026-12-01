"""Test record processing and output review for the desktop processor."""
import math
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView,
    QLineEdit, QProgressBar, QScrollArea, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from app_paths import DATA_ROOT
from processing_control import ProcessingControl
from processor_art import processor_icon
from processor_theme import choose_source_directory, choose_source_zip
from ui_components import button, label


DRIFT_TOOLTIP = ('取最早 5 分钟有效注视，按分钟计算平均角度误差。'
                 '漂移为每分钟误差变化的拟合斜率除以第 1 分钟平均角度误差。')
DRIFT_UNAVAILABLE = {
    'insufficient_duration': ('不足 5 分钟', '累计有效注视不足 5 分钟。'),
    'missing_angular_samples': ('角度样本不足', '用于计算的 5 个一分钟区间均需有有效角度样本。'),
    'zero_baseline': ('基线为 0', '第 1 分钟平均角度误差为 0，无法计算相对变化。'),
}


class TestDataTask(QThread):
    progress = pyqtSignal(int, str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, action, allow_pause, parent):
        super().__init__(parent)
        self.action = action
        self.allow_pause = allow_pause
        self.control = ProcessingControl()

    def run(self):
        try:
            result = self.action(self.progress.emit, self.control.should_stop)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)
        else:
            self.completed.emit(result)


class TestDataProcessingPage(QWidget):
    busy_changed = pyqtSignal(bool)
    library_requested = pyqtSignal()
    source_selected = pyqtSignal(str)
    CALIBRATION_CHOICES = (9, 5, 3, 1)

    def __init__(self, processing_options, parent=None):
        super().__init__(parent)

        self.processing_options = processing_options
        self._worker = None
        self._result = None
        self.setAcceptDrops(True)
        self.setObjectName('ProcessorMain')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName('ProcessorMain')
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        content = QVBoxLayout(body)
        content.setContentsMargins(24, 22, 24, 24)
        content.setSpacing(14)
        content.addWidget(label('测试数据处理', 'ProcessorTitle'))

        self.source_card, source_fields = self._card('测试记录')
        select = QHBoxLayout()
        self.source_path = QLineEdit()
        self.source_path.setAcceptDrops(False)
        self.source_path.setAccessibleName('测试数据文件夹或 ZIP')
        self.source_path.setPlaceholderText('选择或拖入文件夹、ZIP，也可输入路径后按回车')
        self.source_path.returnPressed.connect(lambda: self.set_directory(self.source_path.text()))
        self.source_path.textEdited.connect(self._source_edited)
        select.addWidget(self.source_path, 1)
        select.addWidget(self._button('选择文件夹', 'folder', self.choose_directory))
        self.import_zip = self._button('导入 ZIP', 'file', self.choose_zip)
        self.import_zip.setAccessibleName('导入测试记录 ZIP')
        select.addWidget(self.import_zip)
        self.library_button = self._button('从数据中选择', 'folder', self.library_requested.emit)
        select.addWidget(self.library_button)
        source_fields.addLayout(select)
        self.records = QTreeWidget()
        self.records.setAccessibleName('测试人员与记录，勾选人员可选择其所有测试记录')
        self.records.setHeaderLabels(('人员 / 测试记录', '校准点', '状态'))
        self.records.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.records.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.records.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.records.setMinimumHeight(154)
        self.records.setMaximumHeight(242)
        self.records.setAlternatingRowColors(True)
        self.records.setUniformRowHeights(True)
        self.records.setStyleSheet('QTreeWidget { background:#FFFFFF; alternate-background-color:#F8FAFF; '
                                   'border:1px solid #E4EBF9; border-radius:11px; } '
                                   'QTreeWidget::item { padding:5px 3px; }')
        self.records.itemChanged.connect(self._record_changed)
        self.records.hide()
        source_fields.addWidget(self.records)
        selection_actions = QHBoxLayout()
        self.select_all = button('全选', lambda: self._set_selection(Qt.CheckState.Checked))
        self.clear_selection = button('清空选择', lambda: self._set_selection(Qt.CheckState.Unchecked))
        for action in (self.select_all, self.clear_selection):
            action.hide()
            selection_actions.addWidget(action)
        self.record_summary = self._text('', 'Muted')
        self.record_summary.hide()
        selection_actions.addWidget(self.record_summary, 1)
        self.open_record_info = self._button('采集参数', 'file', self._open_selected_record)
        self.open_record_info.hide()
        selection_actions.addWidget(self.open_record_info)
        source_fields.addLayout(selection_actions)
        content.addWidget(self.source_card)

        self.settings_card, settings_fields = self._card('分析设置')
        fields = QFormLayout()
        fields.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        fields.setHorizontalSpacing(14)
        fields.setVerticalSpacing(8)
        settings_fields.addLayout(fields)
        self.models = QComboBox()
        self.models.currentIndexChanged.connect(self._update_start)
        fields.addRow('模型', self.models)
        self.calibration_points = QComboBox()
        self.calibration_points.currentIndexChanged.connect(self._update_start)
        self.calibration_points.setToolTip('使用所选数量的已录制校准点拟合屏幕坐标。')
        fields.addRow('校准点数', self.calibration_points)
        self.calibration_discard = self._seconds(.5)
        self.calibration_discard.setToolTip('每个校准点出现后，舍弃这段时间内的帧。')
        fields.addRow('校准点出现后舍弃', self.calibration_discard)
        self.fixation_discard = self._seconds(0)
        self.fixation_discard.setToolTip('每个测试目标出现后，舍弃这段时间内的帧。')
        fields.addRow('测试点出现后舍弃', self.fixation_discard)
        content.addWidget(self.settings_card)

        result_card, result_fields = self._card('处理结果')
        self.status = self._text('选择测试记录后开始处理', 'Muted')
        result_fields.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        result_fields.addWidget(self.progress)

        self.result_title = self._text('', 'ProcessorHeading')
        self.result_title.hide()
        result_fields.addWidget(self.result_title)
        self.metrics_bar = QWidget()
        self.metrics_bar.setObjectName('ProcessorStatusBar')
        self.metrics_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        metrics = QGridLayout(self.metrics_bar)
        metrics.setContentsMargins(12, 9, 12, 9)
        metrics.setHorizontalSpacing(14)
        metrics.setVerticalSpacing(8)
        self.metrics = {}
        for index, (key, title) in enumerate((
            ('mean_angular_error_deg', '平均角度误差 (°)'), ('rmse_angular_error_deg', 'RMSE (°)'),
            ('drift_5min_pct_per_min', '5 min 漂移 (%/min)'),
            ('mean_error_cm', '平均距离误差'), ('valid_frames', '有效帧'), ('evaluated_trials', '有效试次'),
        )):
            column = QVBoxLayout()
            column.setSpacing(2)
            heading = label(title, 'Muted')
            column.addWidget(heading)
            value = self._text('—', 'ProcessorHeading')
            column.addWidget(value)
            row, col = divmod(index, 3)
            metrics.addLayout(column, row, col)
            metrics.setColumnStretch(col, 1)
            self.metrics[key] = value
            if key == 'drift_5min_pct_per_min':
                heading.setToolTip(DRIFT_TOOLTIP)
        self.metrics_bar.hide()
        result_fields.addWidget(self.metrics_bar)

        self.batch_summary = self._text('', 'ProcessorHeading')
        self.batch_summary.setAccessibleName('测试结果汇总')
        self.batch_summary.hide()
        result_fields.addWidget(self.batch_summary)
        self.batch_table = QTableWidget(0, 7)
        self.batch_table.setAccessibleName('测试结果按人员汇总')
        self.batch_table.setHorizontalHeaderLabels((
            '姓名', '编号', '完成记录', '平均角误差 (°)', 'RMSE (°)', '平均距离误差 (cm)', '有效角度帧',
        ))
        self.batch_table.verticalHeader().hide()
        self.batch_table.setShowGrid(False)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.batch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.batch_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.batch_table.setMinimumHeight(144)
        self.batch_table.setMaximumHeight(270)
        self.batch_table.hide()
        result_fields.addWidget(self.batch_table)

        self.batch_issues = self._text('', 'Muted')
        self.batch_issues.hide()
        result_fields.addWidget(self.batch_issues)

        actions = QHBoxLayout()
        self.open_txt = self._button('打开数据 TXT', 'file', lambda: self._open_result('txt_path'))
        self.open_report = self._button('打开指标报告', 'chart', lambda: self._open_result('report_path'))
        self.open_folder = self._button('打开结果文件夹', 'folder', lambda: self._open_result('analysis_path'))
        for action in (self.open_txt, self.open_report, self.open_folder):
            action.setEnabled(False)
            actions.addWidget(action)
        actions.addStretch(1)
        self.pause_button = button('暂停', self.toggle_pause)
        self.pause_button.hide()
        actions.addWidget(self.pause_button)
        self.stop_button = button('取消处理', self.request_stop)
        self.stop_button.hide()
        actions.addWidget(self.stop_button)
        self.start_button = self._button('开始处理', 'play', self.start_processing, primary=True)
        self.start_button.setObjectName('ProcessorStartAction')
        self.start_button.setEnabled(False)
        actions.addWidget(self.start_button)
        result_fields.addLayout(actions)
        content.addWidget(result_card)
        content.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        self._set_calibration_choices(9)
        self.refresh_models()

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

    @staticmethod
    def _text(value, kind):
        field = label(value, kind, wrap=True)
        field.setTextFormat(Qt.TextFormat.PlainText)
        field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return field

    @staticmethod
    def _seconds(default):
        seconds = QDoubleSpinBox()
        seconds.setRange(0, 600)
        seconds.setDecimals(2)
        seconds.setSingleStep(.1)
        seconds.setValue(default)
        seconds.setSuffix(' 秒')
        seconds.setKeyboardTracking(False)
        return seconds

    @property
    def busy(self):
        return self._worker is not None

    def choose_directory(self):
        initial = Path(self.source_path.text()) if self.source_path.text() else DATA_ROOT
        path = choose_source_directory(self, initial.parent if initial.is_file() else initial)
        if path:
            self.set_directory(path)

    def choose_zip(self):
        path = choose_source_zip(self, self.source_path.text() or DATA_ROOT)
        if path:
            self.set_directory(path)

    def refresh_models(self):
        from model_runtime import DEFAULT_PROCESSING_MODEL_ID, test_models

        selected = self.models.currentData()
        blocked = self.models.blockSignals(True)
        self.models.clear()
        for model_id, name in test_models():
            self.models.addItem(name, model_id)
        retained = self.models.findData(selected)
        self.models.setCurrentIndex(retained if retained >= 0 else self.models.findData(DEFAULT_PROCESSING_MODEL_ID))
        self.models.blockSignals(blocked)
        self._update_start()

    @staticmethod
    def _dropped_directory(event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            path = Path(urls[0].toLocalFile())
            if path.is_dir() or (path.is_file() and path.suffix.casefold() == '.zip'):
                return path
        return None

    def dragEnterEvent(self, event):
        if not self.busy and self._dropped_directory(event) is not None:
            event.acceptProposedAction()

    def dropEvent(self, event):
        path = self._dropped_directory(event)
        if not self.busy and path is not None:
            self.set_directory(path)
            event.acceptProposedAction()

    def set_directory(self, folder):
        if self.busy:
            return
        source = str(folder).strip().strip('"')
        directory = Path(source).expanduser()
        self.source_path.setText(str(directory) if source else '')
        self._clear_source_records()
        if not source or (not directory.is_dir() and not (directory.is_file() and directory.suffix.casefold() == '.zip')):
            self.status.setText('请选择有效的测试记录文件夹或 ZIP 文件')
            return
        self.source_selected.emit(str(directory))
        from test_data_processing import scan_test_records

        self._begin_task(
            lambda progress, should_stop: scan_test_records(
                directory, should_stop=should_stop, workspace_root=DATA_ROOT, on_progress=progress),
            self._set_records, '正在读取并扫描测试记录…',
        )

    def _source_edited(self, _text):
        if not self.busy:
            self._clear_source_records()
            self.status.setText('按回车扫描输入的文件夹或 ZIP')

    def _clear_source_records(self):
        self.records.clear()
        self.records.hide()
        self.select_all.hide()
        self.clear_selection.hide()
        self.record_summary.hide()
        self.open_record_info.hide()
        self._clear_result()
        self._set_calibration_choices(0)
        self._update_start()

    def _set_records(self, records):
        from test_data_processing import participant_test_key

        blocked = self.records.blockSignals(True)
        self.records.clear()
        groups = {}
        first_valid = None
        for row in records:
            key = participant_test_key(row)
            group = groups.get(key)
            if group is None:
                participant = ' / '.join(str(row[field]) for field in ('name', 'participant_id') if row.get(field))
                group = groups[key] = QTreeWidgetItem(self.records, (participant or '未填写人员信息', '', ''))
                group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            title = str(row.get('created_local') or Path(row['path']).name).replace('T', ' ')
            if row.get('test_index'):
                title = f'第 {row["test_index"]} 次测试   {title}'
            item = QTreeWidgetItem(group, (title, str(row.get('calibration_count') or '—'),
                                            '可处理' if row.get('processable') else '不可处理'))
            item.setData(0, Qt.ItemDataRole.UserRole, row)
            item.setToolTip(0, str(row['path']))
            item.setToolTip(2, str(row.get('error') or '可处理'))
            if row.get('processable'):
                item.setCheckState(0, Qt.CheckState.Unchecked)
                if first_valid is None:
                    first_valid = item
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        if first_valid is not None:
            first_valid.setCheckState(0, Qt.CheckState.Checked)
            first_valid.parent().setExpanded(True)
            self.records.setCurrentItem(first_valid)
        for group in groups.values():
            checkable = self._checkable_children(group)
            group.setText(2, f'{len(checkable)} / {group.childCount()} 条可处理')
            if checkable:
                group.setFlags(group.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                self._sync_group(group)
        if self.records.topLevelItemCount() == 1:
            self.records.topLevelItem(0).setExpanded(True)
        self.records.blockSignals(blocked)
        self.records.setVisible(bool(records))
        self.select_all.setVisible(first_valid is not None)
        self.clear_selection.setVisible(first_valid is not None)
        self._selection_changed()

    def _groups(self):
        return (self.records.topLevelItem(index) for index in range(self.records.topLevelItemCount()))

    @staticmethod
    def _checkable_children(group):
        return [group.child(index) for index in range(group.childCount())
                if group.child(index).flags() & Qt.ItemFlag.ItemIsUserCheckable]

    def _selected_records(self):
        return [item.data(0, Qt.ItemDataRole.UserRole) for group in self._groups()
                for item in self._checkable_children(group) if item.checkState(0) == Qt.CheckState.Checked]

    def _sync_group(self, group):
        children = self._checkable_children(group)
        if not children:
            return
        count = sum(item.checkState(0) == Qt.CheckState.Checked for item in children)
        if count == len(children):
            state = Qt.CheckState.Checked
        elif count:
            state = Qt.CheckState.PartiallyChecked
        else:
            state = Qt.CheckState.Unchecked
        group.setCheckState(0, state)

    def _record_changed(self, item, column):
        if column != 0:
            return
        blocked = self.records.blockSignals(True)
        group = item.parent()
        if group is None:
            group = item
            state = item.checkState(0)
            if state == Qt.CheckState.PartiallyChecked:
                state = Qt.CheckState.Checked
            for child in self._checkable_children(group):
                child.setCheckState(0, state)
        self._sync_group(group)
        self.records.blockSignals(blocked)
        self._selection_changed()

    def _set_selection(self, state):
        blocked = self.records.blockSignals(True)
        for group in self._groups():
            for item in self._checkable_children(group):
                item.setCheckState(0, state)
            self._sync_group(group)
        self.records.blockSignals(blocked)
        self._selection_changed()

    def _selection_changed(self):
        selected = self._selected_records()
        limit = min((int(row['calibration_count']) for row in selected), default=0)
        self._clear_result()
        self._set_calibration_choices(limit)
        self.record_summary.setVisible(bool(selected))
        self.open_record_info.setVisible(len(selected) == 1)
        if len(selected) == 1:
            record = selected[0]
            duration = float(record.get('valid_duration_s') or record.get('duration_s') or 0)
            correct = record.get('correct_trials') or 0
            total = record.get('total_trials') or 0
            details = [f'{limit} 个校准点']
            if record.get('point_count'):
                details.append(f'{record["point_count"]} 个测试点')
            details.append(f'答对 {correct} / {total} 次')
            target = record.get('requested_valid_s')
            details.append(f'有效注视 {duration:.1f} / {target:.1f} 秒' if target is not None
                           else f'有效注视 {duration:.1f} 秒')
            self.record_summary.setText('    '.join(details))
            self.status.setText('可以开始处理')
        elif selected:
            from test_data_processing import participant_test_key

            count = len({participant_test_key(row) for row in selected})
            self.record_summary.setText(f'已选择 {count} 人，{len(selected)} 条记录')
            self.status.setText('所选记录将使用相同的模型和校准设置')
        elif self.records.topLevelItemCount() == 0:
            self.status.setText('所选数据中没有可识别的测试记录')
        elif all(not self._checkable_children(group) for group in self._groups()):
            self.status.setText('所选数据中没有可以处理的测试记录')
        else:
            self.status.setText('勾选人员或测试记录后开始处理')
        self._update_start()

    def _set_calibration_choices(self, limit):
        selected = self.calibration_points.currentData()
        blocked = self.calibration_points.blockSignals(True)
        self.calibration_points.clear()
        for count in self.CALIBRATION_CHOICES:
            if count <= limit:
                self.calibration_points.addItem(f'{count} 点', count)
        retained = self.calibration_points.findData(selected)
        if retained >= 0:
            self.calibration_points.setCurrentIndex(retained)
        self.calibration_points.setEnabled(self.calibration_points.count() > 0)
        self.calibration_points.blockSignals(blocked)

    def _update_start(self, *_):
        self.start_button.setEnabled(not self.busy and bool(self._selected_records())
                                     and self.models.currentData() is not None
                                     and self.calibration_points.currentData() is not None)

    def start_processing(self):
        if self.busy or not self.start_button.isEnabled():
            return
        from test_data_processing import process_test_batch, process_test_record

        records = self._selected_records()
        model_name = self.models.currentText()
        points = self.calibration_points.currentData()
        try:
            options = {
                **self.processing_options(), 'model_id': self.models.currentData(),
                'calibration_points': points,
                'calibration_discard_s': self.calibration_discard.value(),
                'fixation_discard_s': self.fixation_discard.value(),
            }
        except ValueError as error:
            self.status.setText(str(error))
            return
        self._clear_result()

        if len(records) > 1:
            def run(on_progress, should_stop):
                return process_test_batch(records, DATA_ROOT / 'test_batch_results', model_name=model_name,
                                          on_progress=on_progress, should_stop=should_stop, **options)

            on_completed = lambda result: self._show_batch_result(result, model_name, points)
        else:
            def run(on_progress, should_stop):
                return process_test_record(records[0]['path'], on_progress=on_progress,
                                           should_stop=should_stop, **options)

            on_completed = lambda result: self._show_result(result, model_name, points)
        self._begin_task(run, on_completed, '正在读取测试数据并加载模型…', allow_pause=True)

    def _begin_task(self, action, on_completed, status, *, allow_pause=False):
        worker = TestDataTask(action, allow_pause, self)
        worker.progress.connect(self._on_progress)
        worker.completed.connect(on_completed)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(self._on_cancelled)
        worker.finished.connect(self._on_finished)
        self._worker = worker
        self.source_card.setEnabled(False)
        self.settings_card.setEnabled(False)
        self._update_start()
        self.start_button.hide()
        self.pause_button.setText('暂停')
        self.pause_button.setEnabled(True)
        self.pause_button.setVisible(allow_pause)
        self.stop_button.setText('取消处理' if allow_pause else '取消扫描')
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText(status)
        self.busy_changed.emit(True)
        worker.start()

    def toggle_pause(self):
        worker = self._worker
        if worker is None or not worker.allow_pause or worker.control.is_cancelled():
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
            self.status.setText('正在取消处理…' if self._worker.allow_pause else '正在取消扫描…')

    def _on_progress(self, percent, message):
        if self.busy and not self._worker.control.is_cancelled() and not self._worker.control.is_paused():
            self.progress.setRange(0, 0 if percent < 0 else 100)
            if percent >= 0:
                self.progress.setValue(percent)
            self.status.setText(message)

    def _on_failed(self, message):
        self.status.setText(f'处理失败：{message}')

    def _on_cancelled(self):
        self.status.setText('已取消处理' if self._worker.allow_pause else '已取消扫描')

    def _on_finished(self):
        worker = self._worker
        self._worker = None
        worker.deleteLater()
        self.source_card.setEnabled(True)
        self.settings_card.setEnabled(True)
        self.start_button.show()
        self.pause_button.hide()
        self.stop_button.hide()
        self.progress.hide()
        self._update_start()
        self.busy_changed.emit(False)

    def _clear_result(self):
        self._result = None
        self.metrics_bar.hide()
        self.result_title.hide()
        self.batch_summary.hide()
        self.batch_table.hide()
        self.batch_issues.hide()
        self.open_report.setText('打开指标报告')
        self.open_txt.show()
        for action in (self.open_txt, self.open_report, self.open_folder):
            action.setEnabled(False)

    def _show_batch_result(self, result, model_name, calibration_points):
        self._result = result
        summary = result['summary']
        participants = result['participants']
        self.result_title.setText(f'{model_name}   {calibration_points} 点校准')
        self.result_title.show()

        def display(value, unit=''):
            return '—' if value is None else f'{value:.3f}{unit}'

        lines = []
        for title, metrics in (('人员等权', summary['participant_weighted']),
                               ('逐帧汇总', summary['frame_weighted'])):
            angle = display(metrics['mean_angular_error_deg'], '°')
            rmse = display(metrics['rmse_angular_error_deg'], '°')
            distance = display(metrics['mean_error_cm'], ' cm')
            lines.append(f'{title}   平均角度误差 {angle}   RMSE {rmse}   平均距离误差 {distance}')
        self.batch_summary.setText('\n'.join(lines))
        self.batch_summary.setToolTip(result['averaging_method'])
        self.batch_summary.show()

        self.batch_table.setRowCount(len(participants))
        for index, person in enumerate(participants):
            values = (
                person['name'] or '—', person['participant_id'] or '—',
                f'{person["completed_records"]}/{person["records"]}',
                display(person['mean_angular_error_deg']), display(person['rmse_angular_error_deg']),
                display(person['mean_error_cm']), f'{person["angular_valid_frames"]:,}',
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.batch_table.setItem(index, column, item)
        self.batch_table.show()

        issues = [row for row in result['records'] if row['status'] == 'failed']
        if issues:
            messages = [f'{row["name"] or row["participant_id"] or row["path"]}  '
                        f'{row["created_local"]}  {row["error"]}' for row in issues[:3]]
            if len(issues) > 3:
                messages.append('其余失败记录可在汇总报告中查看。')
            self.batch_issues.setText('\n'.join(messages))
            self.batch_issues.show()

        result_state = '已取消，已完成的结果已保存' if result['cancelled'] else '汇总已保存'
        self.status.setText(f'{result_state}    完成 {summary["completed_records"]}/{summary["records"]} 条记录    '
                            f'{summary["participants_with_angle"]}/{summary["selected_participants"]} 人有角度结果')
        self.open_txt.hide()
        self.open_report.setText('打开汇总报告')
        for key, action in (('report_path', self.open_report), ('analysis_path', self.open_folder)):
            action.setEnabled(bool(result.get(key)))
            action.setToolTip(str(result.get(key) or ''))

    def _show_result(self, result, model_name, calibration_points):
        self._result = result
        summary = result['summary']
        test_index = result.get('test_index')
        prefix = f'第 {test_index} 次测试   ' if test_index else ''
        self.result_title.setText(f'{prefix}{model_name}   {calibration_points} 点校准')
        self.result_title.show()
        for key, value in self.metrics.items():
            number = summary.get(key)
            if key == 'drift_5min_pct_per_min':
                status = summary.get('drift_5min_status')
                if number is not None and math.isfinite(number):
                    display, tooltip = f'{number:+.3f}', DRIFT_TOOLTIP
                else:
                    display, tooltip = DRIFT_UNAVAILABLE.get(status, ('—', DRIFT_TOOLTIP))
                value.setToolTip(tooltip)
            elif number is None or not math.isfinite(number):
                display = '—'
            elif key == 'mean_error_cm':
                display = f'{number:.3f} cm'
            elif key in ('mean_angular_error_deg', 'rmse_angular_error_deg'):
                display = f'{number:.3f}'
            elif key == 'valid_frames':
                display = f'{number:,} / {summary.get("labeled_frames", 0):,}'
            else:
                display = f'{number:,}'
            value.setText(display)
        self.metrics_bar.show()
        self.status.setText('TXT 和指标报告已保存' if summary.get('valid_frames')
                            else '文件已保存，未得到有效预测点')
        for key, action in (('txt_path', self.open_txt), ('report_path', self.open_report),
                            ('analysis_path', self.open_folder)):
            action.setEnabled(bool(result.get(key)))
            action.setToolTip(str(result.get(key) or ''))

    def _open_result(self, key):
        if not self._result or not self._result.get(key):
            return
        self._open_path(Path(self._result[key]))

    def _open_selected_record(self):
        records = self._selected_records()
        if len(records) == 1:
            self._open_path(Path(records[0]['path']) / 'session.json')

    def _open_path(self, path):
        if not path.exists():
            self.status.setText(f'找不到文件：{path}')
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.status.setText(f'请手动打开：{path}')
