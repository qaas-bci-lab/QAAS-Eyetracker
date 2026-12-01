"""Choose a participant, a model and up to two saved experiment results."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFormLayout, QHBoxLayout,
    QListWidget, QListWidgetItem, QVBoxLayout,
)

from model_runtime import experiment_models
from ui_components import button, label
from window_chrome import install_chrome


def _person_key(record):
    identifier = str(record.get('participant_id') or '').strip()
    if identifier:
        return 'id', identifier
    return 'record', record['path']


def _label_record(record):
    created = str(record.get('created') or record.get('created_local') or '')
    try:
        created = datetime.fromisoformat(created).strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        pass
    text = created or Path(record['path']).name
    index = record.get('segment_index')
    if type(index) is int:
        text += f'　第 {index} 段'
    return text


class _DiscoverTask(QThread):
    completed = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, records, parent):
        super().__init__(parent)
        self.records = records

    def run(self):
        try:
            from experiment_analysis_catalog import discover_analysis_records

            self.completed.emit(discover_analysis_records(self.records))
        except Exception as error:
            self.failed.emit(str(error) or '无法读取分析结果')


class ExperimentResultBrowser(QDialog):
    def __init__(self, records, parent=None, *, initial=None, stft_window_s=None):
        super().__init__(parent)
        self.initial = initial or {}
        self.stft_window_s = stft_window_s
        self.people = {}
        self.setWindowTitle('查看实验分析')
        self.resize(580, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 12, 15, 15)
        layout.setSpacing(10)
        install_chrome(self, layout, resizable=True)
        form = QFormLayout()
        self.participant = QComboBox()
        self.participant.setAccessibleName('人员')
        self.model = QComboBox()
        self.model.setAccessibleName('分析模型')
        form.addRow('人员', self.participant)
        form.addRow('模型', self.model)
        layout.addLayout(form)
        self.entries = QListWidget()
        self.entries.setAccessibleName('可查看的实验记录')
        self.entries.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.entries, 1)
        self.status = label('正在查找分析结果', 'Muted', wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.back = button('返回', self.reject)
        self.open_analysis = button('查看分析', self.show_analysis, primary=True)
        self.open_analysis.setEnabled(False)
        actions.addWidget(self.back)
        actions.addWidget(self.open_analysis)
        layout.addLayout(actions)
        self.participant.currentIndexChanged.connect(self.refresh_models)
        self.model.currentIndexChanged.connect(self.refresh_records)
        self.entries.itemChanged.connect(self.update_selection)
        self.entries.itemDoubleClicked.connect(self.open_single)
        self.task = _DiscoverTask(list(records), self)
        self.task.completed.connect(self.set_records)
        self.task.failed.connect(self.status.setText)
        self.task.finished.connect(self.discovery_finished)
        self.task.start()

    def discovery_finished(self):
        task, self.task = self.task, None
        task.deleteLater()

    def set_records(self, records):
        people = defaultdict(list)
        for record in records:
            people[_person_key(record)].append(record)
        self.people = people
        self.participant.blockSignals(True)
        self.participant.clear()
        for key, candidates in sorted(people.items()):
            name = next((str(record['name']) for record in candidates if record.get('name')), '')
            identifier = str(candidates[0].get('participant_id') or '').strip()
            text = '　'.join(value for value in (identifier, name) if value)
            self.participant.addItem(text or Path(candidates[0]['path']).name, key)
        if self.initial.get('path'):
            index = self.participant.findData(_person_key(self.initial))
            if index >= 0:
                self.participant.setCurrentIndex(index)
        self.participant.blockSignals(False)
        self.refresh_models()

    def refresh_models(self):
        prior = self.model.currentData() or self.initial.get('model_id')
        seen = {record['model_id']: record.get('model_name')
                for record in self.people.get(self.participant.currentData(), ())}
        choices = dict(experiment_models())
        self.model.blockSignals(True)
        self.model.clear()
        for model in (*[model for model in choices if model in seen], *sorted(seen.keys() - choices.keys())):
            self.model.addItem(choices.get(model) or seen[model] or model or '未记录模型', model)
        index = self.model.findData(prior)
        if index >= 0:
            self.model.setCurrentIndex(index)
        self.model.blockSignals(False)
        self.refresh_records()

    def refresh_records(self):
        records = [record for record in self.people.get(self.participant.currentData(), ())
                   if record['model_id'] == self.model.currentData()]
        records.sort(key=lambda record: (str(record.get('created') or ''), record.get('segment_index', 0)),
                     reverse=True)
        self.entries.blockSignals(True)
        self.entries.clear()
        for index, record in enumerate(records):
            item = QListWidgetItem(_label_record(record))
            item.setData(Qt.ItemDataRole.UserRole, record)
            item.setToolTip(record['analysis_path'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if index < 2 else Qt.CheckState.Unchecked)
            self.entries.addItem(item)
        self.entries.blockSignals(False)
        self.update_selection()

    def checked(self):
        return [item.data(Qt.ItemDataRole.UserRole) for index in range(self.entries.count())
                if (item := self.entries.item(index)).checkState() == Qt.CheckState.Checked]

    def update_selection(self, *_):
        count = len(self.checked())
        self.open_analysis.setEnabled(1 <= count <= 2)
        if not self.entries.count():
            self.status.setText('没有已完成的实验分析结果')
        elif not 1 <= count <= 2:
            self.status.setText('请选择 1 或 2 条记录')
        else:
            self.status.setText(f'已选 {count} 条记录')

    def open_single(self, item):
        self.entries.blockSignals(True)
        for index in range(self.entries.count()):
            row = self.entries.item(index)
            row.setCheckState(Qt.CheckState.Checked if row is item else Qt.CheckState.Unchecked)
        self.entries.blockSignals(False)
        self.update_selection()
        self.show_analysis()

    def show_analysis(self):
        selected = sorted(self.checked(), key=lambda record: (
            str(record.get('created') or ''), record.get('segment_index', 0)))
        if not 1 <= len(selected) <= 2:
            return
        from experiment_additional_ui import ExperimentAdditionalDialog

        records = {row['analysis_path']: row for row in selected}
        dialog = ExperimentAdditionalDialog(list(records), self, records=records, stft_window_s=self.stft_window_s)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def done(self, result):
        if self.task is None or not self.task.isRunning():
            super().done(result)

    def closeEvent(self, event):
        if self.task is not None and self.task.isRunning():
            event.ignore()
            return
        super().closeEvent(event)


class PersonReportSelectionDialog(QDialog):
    """Choose verified saved results, independently of the current inference model."""

    def __init__(self, records, parent=None, *, initial_model=None):
        super().__init__(parent)
        self.initial_model = initial_model
        self.source_paths = {row['path'] for row in records}
        self.records = []
        self.setWindowTitle('导出个人 PDF')
        self.resize(600, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 18)
        layout.setSpacing(12)
        install_chrome(self, layout, resizable=True)
        form = QFormLayout()
        self.model = QComboBox()
        self.model.setAccessibleName('已处理模型')
        self.model.setEnabled(False)
        form.addRow('已处理模型', self.model)
        layout.addLayout(form)
        self.entries = QListWidget()
        self.entries.setAccessibleName('PDF 导出的实验记录')
        self.entries.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        layout.addWidget(self.entries, 1)
        self.status = label('正在查找已处理的模型结果', 'Muted', wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_button = button('取消', self.reject)
        self.cancel_button.setEnabled(False)
        self.export_button = button('选择保存位置', self.accept, primary=True)
        self.export_button.setEnabled(False)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.export_button)
        layout.addLayout(actions)
        self.model.currentIndexChanged.connect(self.refresh_records)
        self.entries.itemChanged.connect(self.update_selection)
        self.task = _DiscoverTask(list(records), self)
        self.task.completed.connect(self.set_records)
        self.task.failed.connect(self.discovery_failed)
        self.task.finished.connect(self.discovery_finished)
        self.task.start()

    def set_records(self, records):
        self.records = [row for row in records if row['path'] in self.source_paths]
        seen = {row['model_id']: row.get('model_name') for row in self.records}
        names = dict(experiment_models())
        self.model.blockSignals(True)
        self.model.clear()
        for model in (*[key for key in names if key in seen], *sorted(seen.keys() - names.keys())):
            self.model.addItem(names.get(model) or seen[model] or model, model)
        index = self.model.findData(self.initial_model)
        if index >= 0:
            self.model.setCurrentIndex(index)
        self.model.blockSignals(False)
        self.model.setEnabled(bool(seen))
        self.refresh_records()

    def refresh_records(self):
        matching = [row for row in self.records if row['model_id'] == self.model.currentData()]
        matching.sort(key=lambda row: (row.get('participant_id', ''), row.get('created', ''),
                                       row.get('segment_index', 0), row['path']))
        self.entries.blockSignals(True)
        self.entries.clear()
        for row in matching:
            person = '　'.join(str(row.get(key) or '') for key in ('participant_id', 'name')).strip()
            item = QListWidgetItem(f'{person or "未记录人员"}　|　{_label_record(row)}')
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(row['analysis_path'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.entries.addItem(item)
        self.entries.blockSignals(False)
        self.update_selection()

    def selected_folders(self):
        return [item.data(Qt.ItemDataRole.UserRole)['analysis_path'] for index in range(self.entries.count())
                if (item := self.entries.item(index)).checkState() == Qt.CheckState.Checked]

    def update_selection(self, *_):
        count = len(self.selected_folders())
        self.export_button.setEnabled(bool(count) and self.task is None)
        if not self.model.count():
            self.status.setText('所选记录没有可导出的已处理结果')
            return
        missing = len(self.source_paths) - self.entries.count()
        self.status.setText(f'已选 {count} 条记录' + (f'；另 {missing} 条没有此模型的处理结果' if missing else ''))

    def discovery_failed(self, message):
        self.status.setText(message)

    def discovery_finished(self):
        task, self.task = self.task, None
        task.deleteLater()
        self.cancel_button.setEnabled(True)
        self.export_button.setEnabled(bool(self.selected_folders()))
        if self.model.count():
            self.model.setFocus()

    def done(self, result):
        if self.task is None:
            if result != QDialog.DialogCode.Accepted or self.selected_folders():
                super().done(result)

    def closeEvent(self, event):
        if self.task is not None:
            event.ignore()
        else:
            super().closeEvent(event)

