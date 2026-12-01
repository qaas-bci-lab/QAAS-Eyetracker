"""Data sources, contextual actions and seven-day removal recovery."""
from pathlib import Path
import os
import subprocess

from PyQt6.QtCore import QPointF, QSize, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from processor_data_catalog import CatalogError
from processor_theme import choose_source_directory, choose_source_zip, install_processor_theme
from ui_components import button, label
from processor_art import processor_icon
from processor_workspace_ui import page_header
from window_chrome import install_chrome


_MODE_NAMES = {'experiment': '实验', 'test': '测试', 'mixed': '实验 / 测试', 'unknown': '待识别'}


def _row_button(caption, callback, width):
    control = button(caption, callback)
    control.setStyleSheet('QPushButton { min-height:32px; max-height:32px; '
                         f'min-width:{width - 18}px; max-width:{width - 18}px; '
                         'padding:0 8px; border-radius:8px; }')
    control.setFixedSize(width, 34)
    return control


def _more_icon():
    pixmap = QPixmap(20, 20)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#203964'))
    for x in (4, 10, 16):
        painter.drawEllipse(QPointF(x, 10), 1.5, 1.5)
    painter.end()
    return QIcon(pixmap)


class _CatalogTask(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.completed.emit(self.action())
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)


class RemovalChoiceDialog(QDialog):
    def __init__(self, entry, plan, reason='', parent=None):
        super().__init__(parent)
        self.choice = None
        self.setWindowTitle('移除数据')
        self.resize(620, 430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)
        install_chrome(self, layout, resizable=True)
        title = label(entry.name, 'ProcessorHeading', wrap=True)
        title.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(title)
        layout.addWidget(label('两种方式均可在“回收站”中于7天内恢复。', 'Muted', wrap=True))
        layout.addWidget(label('关联文件位置', 'ProcessorHeading'))
        paths = tuple(plan.paths) if plan is not None else (entry.path,)
        self.paths = QPlainTextEdit('\n'.join(paths) if paths else '文件已不存在，仅保留条目恢复信息')
        self.paths.setReadOnly(True)
        self.paths.setMaximumHeight(110)
        self.paths.setStyleSheet('QPlainTextEdit { background:#FDFEFF; border:1px solid #DFE7F9; '
                                'border-radius:8px; padding:6px; }')
        self.paths.setAccessibleName('本次移除涉及的文件路径')
        layout.addWidget(self.paths)
        if plan is not None and plan.shared_paths:
            layout.addWidget(label('共用文件保留：' + '\n'.join(plan.shared_paths), 'Muted', wrap=True))
        if reason:
            layout.addWidget(label(reason, 'Muted', wrap=True))
        self.entry_only = button('仅移除条目\n保留磁盘上的文件', lambda: self._choose(False))
        self.with_files = button('移除文件及条目\n文件暂存7天，到期后清理', lambda: self._choose(True))
        for control in (self.entry_only, self.with_files):
            control.setStyleSheet('QPushButton { min-height:62px; max-height:62px; padding:0 16px; text-align:left; }')
            layout.addWidget(control)
        self.with_files.setEnabled(plan is not None and bool(plan.paths))
        self.with_files.setStyleSheet(self.with_files.styleSheet() + ' QPushButton { color:#B43143; border:1px solid #E3B4BC; background:#FFF6F7; } '
                                     'QPushButton:hover:enabled { background:#FDE8EC; } '
                                     'QPushButton:disabled { color:#9DA6B7; background:#F3F5F8; border-color:#E3E8F0; }')
        footer = QHBoxLayout();footer.addStretch()
        self.cancel_button = button('取消', self.reject)
        self.cancel_button.setDefault(True)
        footer.addWidget(self.cancel_button);layout.addLayout(footer)
        install_processor_theme(self)

    def _choose(self, delete_files):
        self.choice = delete_files
        self.accept()


class _LibraryBrowser(QWidget):
    changed = pyqtSignal()
    refreshed = pyqtSignal()
    selection_changed = pyqtSignal()
    entry_requested = pyqtSignal(object)
    busy_changed = pyqtSignal(bool)

    def __init__(self, catalog, *, mode=None, picker=False, parent=None):
        super().__init__(parent)
        self.catalog, self.mode, self.picker = catalog, mode, picker
        self.entries = []
        self._checked_entries = {}
        self._task = None
        self._result = None
        self._error = ''
        self.setObjectName('ProcessorCard')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self);layout.setContentsMargins(0, 0, 0, 0);layout.setSpacing(0)
        toolbar_widget = QWidget()
        toolbar = QHBoxLayout(toolbar_widget);toolbar.setContentsMargins(20, 18, 20, 18);toolbar.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索名称、人员或路径');self.search.setAccessibleName('搜索数据')
        self.search.addAction(processor_icon('search', size=18), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True);self.search.textChanged.connect(self.refresh)
        toolbar.addWidget(self.search, 1)
        self.add_folder_button = button('添加文件夹', self.add_folder)
        self.add_zip_button = button('添加 ZIP', self.add_zip)
        self.removed_button = button('回收站', self.show_removed)
        self.removed_button.hide()
        self.refresh_button = button('刷新', self.refresh)
        self.refresh_button.setIcon(processor_icon('refresh', size=16))
        self.add_folder_button.setIcon(processor_icon('folder', size=16))
        self.add_zip_button.setIcon(processor_icon('file', size=16))
        self.refresh_button.setProperty('quiet', True)
        self._toolbar = (self.search, self.add_folder_button, self.add_zip_button, self.removed_button, self.refresh_button)
        for control in (self.add_folder_button, self.add_zip_button, self.refresh_button):
            control.setAccessibleName(control.text());toolbar.addWidget(control)
        layout.addWidget(toolbar_widget)
        summary = QWidget();summary.setObjectName('DataSummaryStrip')
        summary.setMinimumHeight(74)
        summary.setStyleSheet('QWidget#DataSummaryStrip { background:#F7FAFE; border-top:1px solid #DCE6F5; border-bottom:1px solid #DCE6F5; }')
        counts = QHBoxLayout(summary);counts.setContentsMargins(22, 20, 22, 20);counts.setSpacing(28)
        def metric(caption, symbol):
            group = QHBoxLayout();group.setSpacing(9)
            mark = QLabel();mark.setPixmap(processor_icon(symbol, size=18).pixmap(18,18));group.addWidget(mark)
            group.addWidget(label(caption,'Muted'))
            value=label('0','ProcessorHeading');group.addWidget(value)
            counts.addLayout(group)
            return value
        self.total_count=metric('全部数据','archive')
        self.test_count=metric('测试数据','target')
        self.experiment_count=metric('实验数据','layers')
        counts.addStretch()
        self.path_status=label('', 'Muted');counts.addWidget(self.path_status)
        layout.addWidget(summary)
        self.table = QTableWidget(0, 7)
        self.table.setAccessibleName('已保存的数据目录')
        self.table.setHorizontalHeaderLabels(('名称', '类型', '来源', '记录 / 人员', '保存路径', '状态', '操作'))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False);self.table.setShowGrid(False);self.table.setWordWrap(False)
        self.table.setStyleSheet('QTableWidget { border:0; border-radius:0; background:#FFFFFF; } '
                                'QHeaderView::section { background:#FFFFFF; border:0; border-bottom:1px solid #DCE6F5; padding:13px 12px; } '
                                'QTableWidget::item { border-bottom:1px solid #E3EBF7; padding:10px 12px; }')
        self.table.verticalHeader().hide();self.table.verticalHeader().setDefaultSectionSize(68)
        header = self.table.horizontalHeader();header.setMinimumSectionSize(64)
        header.setFixedHeight(48)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive);self.table.setColumnWidth(4, 230)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed);self.table.setColumnWidth(6, 274)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.itemChanged.connect(self._check_changed)
        self.table.itemDoubleClicked.connect(lambda *_: self.request_current())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._path_menu)
        layout.addWidget(self.table)
        footer = QWidget();footer_layout=QHBoxLayout(footer);footer_layout.setContentsMargins(20, 14, 20, 14)
        self.status = label('', 'Muted', wrap=True);self.status.setTextFormat(Qt.TextFormat.PlainText)
        footer_layout.addWidget(self.status, 1)
        self.checked_status=label('', 'Muted');footer_layout.addWidget(self.checked_status)
        layout.addWidget(footer)
        layout.addStretch(1)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._background_menu)
        self.refresh()

    @property
    def busy(self):
        return self._task is not None

    def current_entry(self):
        if self.busy:
            return None
        rows = self.table.selectionModel().selectedRows()
        index = rows[0].row() if rows else -1
        return self.entries[index] if 0 <= index < len(self.entries) else None

    @staticmethod
    def _available(entry):
        return bool(entry.available)

    def refresh(self, *_):
        if self.busy:
            return
        current = self.current_entry();selected_id = current.id if current else None
        try:
            self.entries = list(self.catalog.query(text=self.search.text().strip(), mode=self.mode))
            if self.picker:
                # Keep checks outside the current search, but discard unavailable/removed entries.
                available = {entry.id: entry for entry in self.catalog.query(mode=self.mode) if self._available(entry)}
                self._checked_entries = {key: available[key] for key in self._checked_entries if key in available}
        except (CatalogError, OSError, ValueError, TypeError) as error:
            self.entries = [];self.table.setRowCount(0)
            self._checked_entries.clear()
            self._update_summary()
            self.status.setText('无法读取数据列表：' + str(error));self.selection_changed.emit();return
        blocked = self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False);self.table.clearContents();self.table.setRowCount(len(self.entries))
        selected_row = None
        for row, entry in enumerate(self.entries):
            available = self._available(entry);path = str(entry.path)
            kind = 'ZIP' if entry.kind == 'zip' else '文件夹'
            mode = _MODE_NAMES.get(entry.mode, '待识别')
            source = {'manual': '手动添加', 'upload': '平板上传'}.get(entry.source, entry.source or '手动添加')
            values = (entry.name, f'{mode} / {kind}', source, entry.summary, path, '路径可用' if available else '路径失效', '')
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value));item.setData(Qt.ItemDataRole.UserRole, entry.id)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.ItemIsSelectable if available else Qt.ItemFlag.NoItemFlags))
                if self.picker and column == 0:
                    if available:item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if entry.id in self._checked_entries else Qt.CheckState.Unchecked)
                if not available:
                    item.setForeground(QColor('#8793A9'));item.setBackground(QColor('#F1F3F7'))
                elif column == 5:
                    item.setForeground(QColor('#14744F'))
                    item.setIcon(processor_icon('check', color='#14744F', size=14))
                if column == 0:item.setIcon(processor_icon('file', color='#4F84DA' if available else '#99A6BC', size=17))
                item.setToolTip(path if column == 4 else str(value));self.table.setItem(row, column, item)
            actions = QWidget();actions.setObjectName('DataRowActions')
            actions.setStyleSheet('QWidget#DataRowActions { background:transparent; }')
            actions_layout = QHBoxLayout(actions);actions_layout.setContentsMargins(8, 0, 8, 0);actions_layout.setSpacing(4)
            actions_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            caption = ('已勾选' if entry.id in self._checked_entries else '勾选') if self.picker else '用于处理'
            use = _row_button(caption, lambda _checked=False, item=entry: self.request_entry(item), 80)
            use.setObjectName('DataRowSelect')
            if self.picker:
                use.setCheckable(True);use.setChecked(entry.id in self._checked_entries)
            use.setAccessibleName(('选择数据 ' if self.picker else '处理数据 ') + entry.name);use.setEnabled(available)
            use.setStyleSheet(use.styleSheet() + ' QPushButton:enabled { background:#EDF4FF; border-color:#D3E2FF; color:#1856C7; }')
            copy = _row_button('复制路径', lambda _checked=False, item=entry: self.copy_path(item), 96)
            remove = _row_button('移除', lambda _checked=False, item=entry: self.remove_entry(item), 68)
            for control, symbol in ((copy, 'copy'), (remove, 'trash')):
                control.setIcon(processor_icon(symbol, size=14));control.setIconSize(QSize(14,14))
                control.setStyleSheet(control.styleSheet() + ' QPushButton { background:transparent; border-color:transparent; } '
                                     'QPushButton:hover:enabled { background:#EDF4FF; border-color:#D3E2FF; }')
            copy.setAccessibleName('复制路径 ' + entry.name);remove.setAccessibleName('移除 ' + entry.name)
            actions_layout.addWidget(use);actions_layout.addWidget(copy);actions_layout.addWidget(remove)
            self.table.setCellWidget(row, 6, actions)
            if available and entry.id == selected_id:selected_row = row
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(blocked)
        if selected_row is not None:self.table.selectRow(selected_row)
        missing = sum(not self._available(entry) for entry in self.entries)
        self.status.setText(f'{len(self.entries)} 项数据' + (f'，{missing} 项路径失效' if missing else '')
                            if self.entries else '暂无匹配数据，可添加文件夹或 ZIP')
        self._update_summary()
        self.selection_changed.emit();self.refreshed.emit()

    def checked_entries(self):
        return [entry for entry in self._checked_entries.values() if self._available(entry)]

    def _check_changed(self, item):
        if not self.picker or self.busy or item.column() != 0:return
        entry = next((entry for entry in self.entries if entry.id == item.data(Qt.ItemDataRole.UserRole)), None)
        if entry is None:return
        if item.checkState() == Qt.CheckState.Checked and self._available(entry):
            self._checked_entries[entry.id] = entry
        else:
            self._checked_entries.pop(entry.id, None)
        actions = self.table.cellWidget(item.row(), 6)
        if actions is not None:
            use = actions.findChild(QWidget, 'DataRowSelect')
            if use is not None:
                checked = entry.id in self._checked_entries
                use.setChecked(checked);use.setText('已勾选' if checked else '勾选')
        self.selection_changed.emit()

    def check_visible(self):
        if not self.picker or self.busy:return
        for entry in self.entries:
            if self._available(entry):self._checked_entries[entry.id] = entry
        self.refresh()

    def clear_checked(self):
        if not self.picker or self.busy:return
        self._checked_entries.clear();self.refresh()

    def _update_summary(self):
        self.total_count.setText(str(len(self.entries)))
        self.test_count.setText(str(sum(entry.mode in ('test', 'mixed') for entry in self.entries)))
        self.experiment_count.setText(str(sum(entry.mode in ('experiment', 'mixed') for entry in self.entries)))
        missing = sum(not self._available(entry) for entry in self.entries)
        self.path_status.setText(f'{missing} 项路径失效' if missing else '全部路径可用' if self.entries else '尚无数据')
        self.checked_status.setText(f'已检查 {len(self.entries)} 个路径' if self.entries else '')
        self._size_table()

    def _size_table(self):
        if not hasattr(self, 'table'):return
        scale = min(1.0, max(1, self.width() - 2) / 1578)
        for column, ideal, minimum in ((1,136,104),(2,104,88),(3,198,136),(4,284,170),(5,128,100),(6,330,274)):
            self.table.setColumnWidth(column, max(minimum, round(ideal * scale)))
        desired = self.table.horizontalHeader().height() + max(1, len(self.entries)) * 68 + 2
        self.table.setFixedHeight(min(desired, max(140, self.height() - 206)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_table()

    def _initial(self):
        from app_paths import DATA_ROOT
        current = self.current_entry()
        return str(current.path) if current and self._available(current) else str(DATA_ROOT)

    def add_folder(self):
        path = choose_source_directory(self, self._initial())
        if path:self.add_path(path)

    def add_zip(self):
        path = choose_source_zip(self, self._initial())
        if path:self.add_path(path)

    def add_path(self, path):
        try:entry = self.catalog.add(path, source='manual')
        except (CatalogError, OSError, ValueError, TypeError) as error:
            self.status.setText('无法添加数据：' + str(error));return None
        self.refresh();self.changed.emit();return entry

    def request_current(self):
        entry = self.current_entry()
        if entry is not None:self.request_entry(entry)

    def request_entry(self, entry):
        if self.busy:return
        if not self._available(entry):
            self.refresh();self.status.setText('路径已失效，请恢复文件或重新添加数据');return
        if self.picker:
            if entry.id in self._checked_entries:self._checked_entries.pop(entry.id)
            else:self._checked_entries[entry.id] = entry
            self.refresh()
        else:
            self.entry_requested.emit(entry)

    def copy_path(self, entry):
        QApplication.clipboard().setText(str(entry.path));self.status.setText('已复制路径')

    def open_location(self, entry):
        if not self._available(entry):
            self.refresh();self.status.setText('文件位置已不存在');return
        path = Path(entry.path)
        try:
            if path.is_file() and os.name == 'nt':
                subprocess.Popen(['explorer.exe', '/select,', str(path)])
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent))):
                raise OSError('系统未能打开文件位置')
        except OSError as error:
            self.status.setText('无法打开文件位置：' + str(error))

    def _entry_menu(self, entry, parent=None):
        menu = QMenu(parent or self)
        caption = ('取消勾选' if entry.id in self._checked_entries else '勾选') if self.picker else '用于处理'
        use = menu.addAction(caption, lambda: self.request_entry(entry))
        use.setEnabled(self._available(entry) and not self.busy)
        location = menu.addAction('打开文件位置', lambda: self.open_location(entry))
        location.setEnabled(self._available(entry) and not self.busy)
        menu.addAction('复制路径', lambda: self.copy_path(entry))
        menu.addSeparator()
        remove = menu.addAction('移除…', lambda: self.remove_entry(entry));remove.setEnabled(not self.busy)
        menu.addSeparator()
        recycle = menu.addAction('打开回收站', self.show_removed);recycle.setEnabled(not self.busy)
        return menu

    def _background_menu(self, point):
        if self.busy:return
        menu=QMenu(self)
        menu.addAction('添加文件夹',self.add_folder)
        menu.addAction('添加 ZIP',self.add_zip)
        menu.addSeparator();menu.addAction('打开回收站',self.show_removed)
        menu.exec(self.mapToGlobal(point))

    def _path_menu(self, point):
        index = self.table.indexAt(point)
        if self.busy:return
        if not index.isValid() or index.row() >= len(self.entries):
            self._background_menu(self.mapFromGlobal(self.table.viewport().mapToGlobal(point)));return
        self._entry_menu(self.entries[index.row()]).exec(self.table.viewport().mapToGlobal(point))

    def _run(self, action, message, completed, failed=None):
        if self.busy:return False
        self._result = None;self._error = ''
        task = _CatalogTask(action, self);self._task = task
        self.status.setText(message)
        for control in (*self._toolbar, self.table):control.setEnabled(False)
        self.selection_changed.emit();self.busy_changed.emit(True)
        task.completed.connect(lambda result: setattr(self, '_result', result))
        task.failed.connect(lambda error: setattr(self, '_error', error))
        def finished():
            result, error = self._result, self._error
            self._task = None
            for control in (*self._toolbar, self.table):control.setEnabled(True)
            self.busy_changed.emit(False);self.selection_changed.emit();task.deleteLater()
            if error:
                self.status.setText(error)
                if failed is not None:failed(error)
                QMessageBox.warning(self, '未能完成操作', error)
            else:
                completed(result)
        task.finished.connect(finished);task.start();return True

    def _confirm_remove(self, entry, plan, reason=''):
        dialog = RemovalChoiceDialog(entry, plan, reason, self)
        dialog.exec()
        choice = dialog.choice
        dialog.deleteLater()
        return choice

    def remove_entry(self, entry):
        def plan():
            try:return self.catalog.plan_remove(entry.id), ''
            except (CatalogError, OSError, ValueError) as error:return None, str(error)
        def confirm(result):
            choice = self._confirm_remove(entry, *result)
            if choice is None:self.refresh();return
            def done(removed):
                self.refresh()
                if removed:
                    self.changed.emit();self.status.setText('已移除，可在“回收站”中于7天内恢复')
            self._run(lambda: self.catalog.remove(entry.id, delete_files=choice), '正在移除数据…', done)
        self._run(plan, '正在检查关联文件…', confirm)

    def show_removed(self):
        if self.busy:return
        dialog = RemovedDataDialog(self)
        dialog.exec()
        dialog.deleteLater()


class RemovedDataDialog(QDialog):
    def __init__(self, browser, parent=None):
        super().__init__(parent or browser)
        self.browser = browser
        self._removed_entries = []
        self.setWindowTitle('回收站');self.resize(1060, 520);self.setMinimumSize(760, 360)
        layout = QVBoxLayout(self);layout.setContentsMargins(20, 16, 20, 20);layout.setSpacing(16)
        install_chrome(self, layout, resizable=True)
        layout.addWidget(label('移除后7天内可恢复，也可提前永久清理。仅移除条目的记录，清理时不会删除原文件。', 'Muted', wrap=True))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(('名称', '移除方式', '原路径', '剩余时间', '操作'))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.table.setShowGrid(False)
        self.table.setWordWrap(False);self.table.setAlternatingRowColors(True);self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(54)
        for column in (0, 2):self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (1, 3):self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 180)
        layout.addWidget(self.table, 1)
        self.status = label('', 'Muted');layout.addWidget(self.status)
        footer = QHBoxLayout()
        self.clear_button = button('清空回收站', self.clear_all)
        self.clear_button.setStyleSheet('QPushButton { color:#B43143; border-color:#E3B4BC; background:#FFF6F7; } '
                                       'QPushButton:hover:enabled { background:#FDE8EC; } '
                                       'QPushButton:disabled { color:#9DA6B7; border-color:#E3E8F0; background:#F3F5F8; }')
        self.clear_button.setEnabled(False)
        footer.addWidget(self.clear_button);footer.addStretch()
        self.refresh_button = button('刷新', self.refresh);self.close_button = button('关闭', self.reject)
        footer.addWidget(self.refresh_button);footer.addWidget(self.close_button);layout.addLayout(footer)
        browser.busy_changed.connect(self._busy_changed)
        install_processor_theme(self)
        self.refresh()

    def _busy_changed(self, busy):
        for control in (self.table, self.refresh_button, self.close_button):control.setEnabled(not busy)
        self.clear_button.setEnabled(not busy and bool(self._removed_entries))

    def refresh(self):
        def load():
            self.browser.catalog.purge_expired()
            return self.browser.catalog.list_removed()
        self.status.setText('正在读取回收站…')
        self.browser._run(load, '正在读取回收站…', self._loaded, failed=self.status.setText)

    def _loaded(self, entries):
        self._removed_entries = list(entries)
        self.table.setRowCount(len(entries))
        for row, removed in enumerate(entries):
            seconds = max(0, removed.remaining_days * 86400)
            days, hours = int(seconds // 86400), int((seconds % 86400) // 3600)
            remaining = f'{days}天 {hours}小时' if days else f'{hours}小时' if hours else '不足1小时'
            if not removed.can_restore:remaining='已过期'
            values = (removed.entry.name, '文件及条目' if removed.delete_files else '仅条目', removed.entry.path, remaining)
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value));item.setToolTip(str(value))
                if not removed.can_restore:item.setForeground(QColor('#8793A9'))
                self.table.setItem(row, column, item)
            container=QWidget();row_layout=QHBoxLayout(container);row_layout.setContentsMargins(8, 0, 8, 0)
            row_layout.setSpacing(8);row_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            restore = _row_button('恢复', lambda _checked=False, item=removed: self.restore_entry(item), 64)
            restore.setEnabled(removed.can_restore);restore.setAccessibleName('恢复数据 ' + removed.entry.name)
            purge = _row_button('永久删除', lambda _checked=False, item=removed: self.purge_entries([item]), 84)
            purge.setAccessibleName('永久删除 ' + removed.entry.name)
            purge.setStyleSheet(purge.styleSheet() + ' QPushButton { color:#B43143; border-color:#E3B4BC; background:#FFF6F7; } '
                               'QPushButton:hover:enabled { background:#FDE8EC; }')
            row_layout.addWidget(restore);row_layout.addWidget(purge);self.table.setCellWidget(row,4,container)
        self.clear_button.setEnabled(bool(entries) and not self.browser.busy)
        self.status.setText(f'{len(entries)} 项已移除数据' if entries else '回收站为空')

    def _confirm_purge(self, entries):
        includes_files = sum(item.delete_files for item in entries)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('永久删除' if len(entries) == 1 else '清空回收站')
        box.setTextFormat(Qt.TextFormat.PlainText)
        if len(entries) == 1:
            item = entries[0]
            box.setText('永久删除“' + item.entry.name + '”？')
            detail = ('暂存文件和恢复记录将永久删除，无法恢复。' if item.delete_files
                      else '仅删除恢复记录，原文件保留。此后无法从回收站恢复该条目。')
            box.setInformativeText(detail + '\n\n原路径：' + item.entry.path)
        else:
            box.setText(f'清空回收站中的 {len(entries)} 项记录？')
            detail = f'其中 {includes_files} 项包含暂存文件，将永久删除。' if includes_files else '这些条目只会删除恢复记录。'
            box.setInformativeText(detail + '\n“仅条目”记录对应的原文件保留。\n此操作无法恢复。')
        permanent = box.addButton('永久删除', QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel);box.setEscapeButton(cancel)
        box.layout().setColumnMinimumWidth(1, 420)
        install_processor_theme(box)
        permanent.setStyleSheet('QPushButton { color:#B43143; border-color:#E3B4BC; background:#FFF6F7; } '
                               'QPushButton:hover:enabled { background:#FDE8EC; }')
        box.exec()
        confirmed = box.clickedButton() is permanent
        box.deleteLater()
        return confirmed

    def purge_entries(self, entries):
        if self.browser.busy or not entries:return
        entries = list(entries)
        if not self._confirm_purge(entries):return
        ids = [item.id for item in entries]
        def purge():
            count = self.browser.catalog.purge_removed(ids)
            return count, self.browser.catalog.list_removed()
        def done(result):
            count, remaining = result
            self._loaded(remaining);self.browser.changed.emit()
            self.status.setText(f'已永久删除 {count} 项回收站记录')
        self.status.setText('正在永久清理…')
        self.browser._run(purge, '正在永久清理回收站…', done, failed=self.status.setText)

    def clear_all(self):
        self.purge_entries(self._removed_entries)

    def restore_entry(self, removed):
        def restore():
            self.browser.catalog.restore(removed.id)
            return self.browser.catalog.list_removed()
        def done(entries):
            self._loaded(entries);self.browser.refresh();self.browser.changed.emit()
            self.status.setText('已恢复：' + removed.entry.name)
        self.status.setText('正在恢复…')
        self.browser._run(restore, '正在恢复数据…', done, failed=self.status.setText)

    def reject(self):
        if not self.browser.busy:super().reject()

    def closeEvent(self, event):
        if self.browser.busy:event.ignore()
        else:super().closeEvent(event)


class DataLibraryPage(QWidget):
    changed = pyqtSignal()
    entry_requested = pyqtSignal(object)
    busy_changed = pyqtSignal(bool)

    def __init__(self, catalog, open_entry=None, parent=None):
        super().__init__(parent);self.catalog = catalog
        self.setObjectName('ProcessorMain');self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout=QVBoxLayout(self);layout.setContentsMargins(24,24,24,24);layout.setSpacing(18)
        layout.addWidget(page_header('数据管理', '集中管理实验、测试数据与本地存储路径'))
        self.browser=_LibraryBrowser(catalog,parent=self);self.table=self.browser.table;self.search=self.browser.search
        self.browser.changed.connect(self.changed);self.browser.entry_requested.connect(self.entry_requested)
        self.browser.busy_changed.connect(self.busy_changed)
        if open_entry is not None:self.entry_requested.connect(open_entry)
        layout.addWidget(self.browser,1)

    @property
    def busy(self):return self.browser.busy
    def refresh(self):self.browser.refresh()
    def add_path(self,path):return self.browser.add_path(path)


class DataLibraryPicker(QDialog):
    changed=pyqtSignal()

    def __init__(self,catalog,mode='experiment',parent=None):
        if mode not in ('experiment','test'):raise ValueError('数据选择模式必须是experiment或test')
        super().__init__(parent);self.selected_path='';self.selected_entry=None
        self.selected_paths=[];self.selected_entries=[]
        self.setWindowTitle('选择实验数据' if mode=='experiment' else '选择测试数据')
        self.resize(1160,540);self.setMinimumSize(760,380)
        layout=QVBoxLayout(self);layout.setContentsMargins(20,16,20,20);layout.setSpacing(16)
        install_chrome(self,layout,resizable=True)
        self.browser=_LibraryBrowser(catalog,mode=mode,picker=True,parent=self);self.table=self.browser.table;self.search=self.browser.search
        self.browser.changed.connect(self.changed);self.browser.entry_requested.connect(self._choose_entry)
        self.browser.selection_changed.connect(self._update_selection)
        layout.addWidget(self.browser,1)
        footer=QHBoxLayout();footer.setSpacing(12)
        self.select_all_button=button('全选可用',self.browser.check_visible)
        self.select_all_button.setToolTip('勾选当前搜索结果中路径可用的数据，保留其他已选项')
        self.clear_button=button('清空选择',self.browser.clear_checked)
        self.selection_count=label('已选 0 项','Muted')
        footer.addWidget(self.select_all_button);footer.addWidget(self.clear_button);footer.addWidget(self.selection_count);footer.addStretch()
        self.cancel_button=button('取消',self.reject)
        self.select_button=button('使用所选数据',self.accept,primary=True);self.select_button.setEnabled(False)
        footer.addWidget(self.cancel_button);footer.addWidget(self.select_button);layout.addLayout(footer)
        self.browser.busy_changed.connect(self._update_selection)
        install_processor_theme(self)
        self._update_selection()

    def refresh(self):self.browser.refresh()
    def _update_selection(self, *_):
        count=len(self.browser.checked_entries());busy=self.browser.busy
        self.selection_count.setText(f'已选 {count} 项')
        self.select_button.setEnabled(count>0 and not busy)
        self.cancel_button.setEnabled(not busy)
        self.select_all_button.setEnabled(not busy and any(self.browser._available(entry) for entry in self.browser.entries))
        self.clear_button.setEnabled(not busy and bool(self.browser._checked_entries))
    def _choose_entry(self,entry):
        self.browser.request_entry(entry)
    def accept(self):
        if self.browser.busy:return
        previous=set(self.browser._checked_entries)
        self.refresh()
        if previous != set(self.browser._checked_entries):
            self.browser.status.setText('部分已选数据已移除或路径失效，已取消勾选，请确认剩余选择')
            return
        entries=self.browser.checked_entries()
        if not entries:return
        self.selected_entries=entries;self.selected_paths=[str(entry.path) for entry in entries]
        self.selected_entry=entries[0];self.selected_path=self.selected_paths[0]
        super().accept()
    def reject(self):
        if not self.browser.busy:super().reject()
    def closeEvent(self,event):
        if self.browser.busy:event.ignore()
        else:super().closeEvent(event)
