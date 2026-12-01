"""Check saved model results before a batch and choose which ones to rerun."""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import Qt, QThread
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from ui_components import button, label
from window_chrome import install_chrome


def record_key(path):
    return os.path.normcase(str(Path(path).resolve()))


def previously_analyzed(records, analyses, model_id=None):
    """Match the actual requested model, including historical output folders."""
    saved = {(record_key(row['path']), row.get('model_id')): row for row in analyses}
    duplicates = []
    for row in records:
        requested = model_id if model_id is not None else (
            row.get('acquisition_model_id') or row.get('model_id'))
        existing = saved.get((record_key(row['path']), requested))
        if existing is not None:
            duplicates.append(dict(row, requested_model_id=requested,
                                   existing_analysis_path=existing.get('analysis_path', '')))
    return duplicates


class AnalysisPreflightTask(QThread):
    """Catalog reads may touch many folders, so keep them off the GUI thread."""
    def __init__(self, records, model_id=None, parent=None):
        super().__init__(parent)
        self.records, self.model_id = list(records), model_id
        self.duplicates = []
        self.error = ''

    def run(self):
        try:
            from experiment_analysis_catalog import discover_analysis_records

            self.duplicates = previously_analyzed(
                self.records, discover_analysis_records(self.records), self.model_id)
        except Exception as error:
            self.error = str(error) or '无法检查已有分析结果'


class DuplicateAnalysisDialog(QDialog):
    def __init__(self, records, model_names, parent=None, *, unprocessed_count=0):
        super().__init__(parent)
        self.records = list(records)
        self.setWindowTitle('已有分析结果')
        self.resize(780, min(540, 225 + 44 * len(self.records)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(14)
        layout.addWidget(label('以下记录已使用所选模型分析，勾选需要重新分析的记录。', wrap=True))
        if unprocessed_count:
            layout.addWidget(label(f'另有 {unprocessed_count} 段未分析记录，将正常处理。', wrap=True))
        self.table = QTableWidget(len(self.records), 6)
        self.table.setAccessibleName('已分析记录，勾选需要重新分析的记录')
        self.table.setHorizontalHeaderLabels(('选择', '姓名', '编号', '实验时间', '阶段', '模型'))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        for index, row in enumerate(self.records):
            selected = QTableWidgetItem()
            selected.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                              | Qt.ItemFlag.ItemIsUserCheckable)
            selected.setCheckState(Qt.CheckState.Checked)
            selected.setData(Qt.ItemDataRole.UserRole, row['path'])
            self.table.setItem(index, 0, selected)
            model = row.get('requested_model_id')
            values = (row.get('name') or '', row.get('participant_id') or '',
                      str(row.get('created') or '').replace('T', ' ')[:19],
                      row.get('segment_index') or '', model_names.get(model, model) or '')
            for column, value in enumerate(values, 1):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(index, column, item)
            selected.setToolTip(str(row.get('existing_analysis_path') or row['path']))
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        self.skip_button = button('跳过', self.skip_existing)
        self.skip_button.setToolTip('跳过以上已有结果的记录，继续处理未分析记录')
        self.continue_button = button('继续分析', self.accept, primary=True)
        self.continue_button.setToolTip('重新分析已勾选的记录，并处理未分析记录')
        actions.addWidget(self.skip_button)
        actions.addWidget(self.continue_button)
        layout.addLayout(actions)
        install_chrome(self, resizable=True)

    def selected_paths(self):
        return [self.table.item(index, 0).data(Qt.ItemDataRole.UserRole)
                for index in range(self.table.rowCount())
                if self.table.item(index, 0).checkState() == Qt.CheckState.Checked]

    def skip_existing(self):
        for index in range(self.table.rowCount()):
            self.table.item(index, 0).setCheckState(Qt.CheckState.Unchecked)
        self.accept()
