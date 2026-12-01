"""Shared processor data-library page and picker; catalog removal never deletes files."""
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView,
    QLineEdit, QMenu, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from processor_data_catalog import CatalogError
from processor_theme import choose_source_directory, choose_source_zip, install_processor_theme
from ui_components import button, label
from window_chrome import install_chrome


_MODE_NAMES = {'experiment': '实验', 'test': '测试', 'mixed': '实验 / 测试', 'unknown': '待识别'}


class _LibraryBrowser(QWidget):
    changed = pyqtSignal()
    refreshed = pyqtSignal()
    selection_changed = pyqtSignal()
    entry_requested = pyqtSignal(object)

    def __init__(self, catalog, *, mode=None, picker=False, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.mode = mode
        self.picker = picker
        self.entries = []
        self.setObjectName('ProcessorCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索名称、人员或路径')
        self.search.setAccessibleName('搜索数据')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        toolbar.addWidget(self.search, 1)
        self.add_folder_button = button('添加文件夹', self.add_folder)
        self.add_zip_button = button('添加 ZIP', self.add_zip)
        self.refresh_button = button('刷新', self.refresh)
        for control in (self.add_folder_button, self.add_zip_button, self.refresh_button):
            control.setAccessibleName(control.text())
            toolbar.addWidget(control)
        layout.addLayout(toolbar)
        self.table = QTableWidget(0, 7)
        self.table.setAccessibleName('已保存的数据目录')
        self.table.setHorizontalHeaderLabels(('名称', '类型', '来源', '记录 / 人员', '保存路径', '状态', '操作'))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(54)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(68)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(4, 230)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.itemDoubleClicked.connect(lambda *_: self.request_current())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._path_menu)
        layout.addWidget(self.table, 1)
        self.status = label('', 'Muted', wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.refresh()

    def current_entry(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        index = rows[0].row()
        return self.entries[index] if 0 <= index < len(self.entries) else None

    @staticmethod
    def _available(entry):
        return bool(entry.available)

    def refresh(self, *_):
        current = self.current_entry()
        selected_id = current.id if current else None
        try:
            self.entries = list(self.catalog.query(text=self.search.text().strip(), mode=self.mode))
        except (CatalogError, OSError, ValueError, TypeError) as error:
            self.entries = []
            self.table.setRowCount(0)
            self.status.setText('无法读取数据列表：' + str(error))
            self.selection_changed.emit()
            return
        self.table.setUpdatesEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(self.entries))
        selected_row = None
        for row, entry in enumerate(self.entries):
            available = self._available(entry)
            path = str(entry.path)
            kind = 'ZIP' if Path(path).suffix.casefold() == '.zip' else '文件夹'
            mode = _MODE_NAMES.get(entry.mode, '待识别')
            source = {'manual': '手动添加', 'upload': '平板上传'}.get(entry.source, entry.source or '手动添加')
            summary = entry.summary
            values = (entry.name, f'{mode} · {kind}', source, summary, path,
                      '路径可用' if available else '路径失效', '')
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, entry.id)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.ItemIsSelectable if available else Qt.ItemFlag.NoItemFlags))
                if not available:
                    item.setForeground(QColor('#8793A9'))
                    item.setBackground(QColor('#F1F3F7'))
                item.setToolTip(path if column == 4 else str(value))
                self.table.setItem(row, column, item)
            actions = QWidget()
            actions_layout = QHBoxLayout(actions)
            actions_layout.setContentsMargins(6, 6, 6, 6)
            actions_layout.setSpacing(6)
            use = button('选择' if self.picker else '用于处理', lambda _checked=False, item=entry: self.request_entry(item))
            use.setAccessibleName(('选择数据 ' if self.picker else '处理数据 ') + entry.name)
            use.setEnabled(available)
            copy = button('复制路径', lambda _checked=False, item=entry: self.copy_path(item))
            copy.setAccessibleName('复制路径 ' + entry.name)
            remove = button('移除', lambda _checked=False, item=entry: self.remove_entry(item))
            remove.setAccessibleName('移除数据条目 ' + entry.name)
            remove.setToolTip('只从列表移除，不删除磁盘文件')
            for control in (use, copy, remove):
                actions_layout.addWidget(control)
            self.table.setCellWidget(row, 6, actions)
            if available and entry.id == selected_id:
                selected_row = row
        self.table.setUpdatesEnabled(True)
        if selected_row is not None:
            self.table.selectRow(selected_row)
        missing = sum(not self._available(entry) for entry in self.entries)
        self.status.setText(f'{len(self.entries)} 项数据' + (f'，{missing} 项路径失效' if missing else '')
                            if self.entries else '暂无匹配数据，可添加文件夹或 ZIP')
        self.selection_changed.emit()
        self.refreshed.emit()

    def _initial(self):
        from app_paths import DATA_ROOT
        current = self.current_entry()
        return str(current.path) if current and self._available(current) else str(DATA_ROOT)

    def add_folder(self):
        path = choose_source_directory(self, self._initial())
        if path:
            self.add_path(path)

    def add_zip(self):
        path = choose_source_zip(self, self._initial())
        if path:
            self.add_path(path)

    def add_path(self, path):
        try:
            entry = self.catalog.add(path, source='manual')
        except (CatalogError, OSError, ValueError, TypeError) as error:
            self.status.setText('无法添加数据：' + str(error))
            return None
        self.refresh()
        self.changed.emit()
        return entry

    def request_current(self):
        entry = self.current_entry()
        if entry is not None:
            self.request_entry(entry)

    def request_entry(self, entry):
        if not self._available(entry):
            self.refresh()
            self.status.setText('路径已失效，请恢复文件或重新添加数据')
            return
        self.entry_requested.emit(entry)

    def copy_path(self, entry):
        QApplication.clipboard().setText(str(entry.path))
        self.status.setText('已复制路径')

    def _path_menu(self, point):
        index = self.table.indexAt(point)
        if not index.isValid() or index.row() >= len(self.entries):
            return
        entry = self.entries[index.row()]
        menu = QMenu(self)
        menu.addAction('复制保存路径', lambda: self.copy_path(entry))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def _confirm_remove(self, entry):
        dialog = QMessageBox(QMessageBox.Icon.Question, '移除数据条目',
            f'从数据列表移除“{entry.name}”？\n\n仅移除保存的目录条目，不会删除磁盘上的文件夹、ZIP或采集文件。',
            QMessageBox.StandardButton.NoButton, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        remove = dialog.addButton('移除条目', QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is remove

    def remove_entry(self, entry):
        if not self._confirm_remove(entry):
            return
        try:
            removed = self.catalog.remove(entry.id)
        except (CatalogError, OSError, ValueError, TypeError) as error:
            self.status.setText('无法移除条目：' + str(error))
            return
        self.refresh()
        if removed:
            self.changed.emit()


class DataLibraryPage(QWidget):
    """``open_entry(Entry)`` and ``entry_requested(Entry)`` hand valid paths to existing scans."""
    changed = pyqtSignal()
    entry_requested = pyqtSignal(object)

    def __init__(self, catalog, open_entry=None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.setObjectName('ProcessorMain')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(18)
        layout.addWidget(label('数据', 'ProcessorTitle'))
        self.browser = _LibraryBrowser(catalog, parent=self)
        self.table = self.browser.table
        self.search = self.browser.search
        self.browser.changed.connect(self.changed)
        self.browser.entry_requested.connect(self.entry_requested)
        if open_entry is not None:
            self.entry_requested.connect(open_entry)
        layout.addWidget(self.browser, 1)

    def refresh(self):
        self.browser.refresh()

    def add_path(self, path):
        return self.browser.add_path(path)


class DataLibraryPicker(QDialog):
    """After Accepted, ``selected_path`` is a valid existing path (ZIP or folder)."""
    changed = pyqtSignal()

    def __init__(self, catalog, mode='experiment', parent=None):
        if mode not in ('experiment', 'test'):
            raise ValueError('数据选择模式必须是experiment或test')
        super().__init__(parent)
        self.selected_path = ''
        self.selected_entry = None
        self.setWindowTitle('选择实验数据' if mode == 'experiment' else '选择测试数据')
        self.resize(1160, 540)
        self.setMinimumSize(760, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(16)
        install_chrome(self, layout, resizable=True)
        self.browser = _LibraryBrowser(catalog, mode=mode, picker=True, parent=self)
        self.table = self.browser.table
        self.search = self.browser.search
        self.browser.changed.connect(self.changed)
        self.browser.entry_requested.connect(self._choose_entry)
        self.browser.selection_changed.connect(self._update_selection)
        layout.addWidget(self.browser, 1)
        footer = QHBoxLayout()
        footer.setSpacing(12)
        footer.addStretch()
        self.cancel_button = button('取消', self.reject)
        self.select_button = button('使用所选数据', self.accept, primary=True)
        self.select_button.setAccessibleName('使用所选数据')
        self.select_button.setEnabled(False)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.select_button)
        layout.addLayout(footer)
        install_processor_theme(self)

    def refresh(self):
        self.browser.refresh()

    def _update_selection(self):
        entry = self.browser.current_entry()
        self.select_button.setEnabled(entry is not None and self.browser._available(entry))

    def _choose_entry(self, entry):
        if not self.browser._available(entry):
            self.selected_path = ''
            self.selected_entry = None
            self.refresh()
            return
        self.selected_entry = entry
        self.selected_path = str(entry.path)
        super().accept()

    def accept(self):
        entry = self.browser.current_entry()
        if entry is not None:
            self._choose_entry(entry)
