"""Blue and white styling for the standalone experiment processor and its dialogs."""

from pathlib import Path

from PyQt6.QtCore import QEvent, QLibraryInfo, QObject, Qt, QTranslator
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QHeaderView, QLabel, QTreeView

from ui_symbols import edition_brand_pixmap, icon
from window_chrome import install_chrome


PROCESSOR_STYLE = '''
QWidget { color:#14244E; font-size:14px; }
QMainWindow, QWidget#ProcessorWorkspace {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #F3F7FF,stop:.6 #F8FAFF,stop:1 #EDF3FF);
}
QDialog { background:#F8FAFF; }
QLabel { background:transparent; }
QLabel#ProcessorTitle { color:#08183F; font-size:28px; font-weight:700; }
QLabel#ProcessorSubtitle, QLabel#Muted { color:#5D709B; font-size:14px; }
QLabel#ProcessorHeading, QLabel#SectionTitle, QLabel#CardTitle { color:#10234E; font-size:16px; font-weight:650; }
QLabel#ProcessorStatLabel { color:#1A2D59; font-size:14px; font-weight:550; }
QLabel#ProcessorStatDetail, QLabel#ProcessorPath { color:#6379A8; font-size:12px; }
QLabel#ProcessorNavBrand { color:#FFFFFF; font-size:16px; font-weight:650; }
QWidget#ProcessorTitleAccent { background:#2460FF; border-radius:4px; }
QWidget#ProcessorSidebar {
    background:qlineargradient(x1:0,y1:0,x2:.5,y2:1,stop:0 #4E7CFA,stop:.33 #85A9FF,stop:.73 #C9DBFF,stop:1 #E5EEFF);
    border:0; border-radius:0;
}
QWidget#ProcessorStats, QWidget#ProcessorCard {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #FFFFFF,stop:1 #FAFCFF);
    border:1px solid #EDF2FC; border-radius:20px;
}
QWidget#ProcessorMain { background:#F6F8FF; }
QWidget#ProcessorHero, QWidget#ProcessorWorkflow { background:transparent; border:0; }
QPushButton#ProcessorStep {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #F3F6FF,stop:1 #FAFBFF);
    border:1px solid #EFF3FF; border-radius:18px; min-height:96px; max-height:96px; padding:0;
}
QPushButton#ProcessorStep:focus { border:2px solid #5385F6; }
QPushButton#ProcessorStep:hover:enabled { background:#EDF3FF; border-color:#B8CDFB; }
QLabel#ProcessorStepNumber {
    background:#E3EBFF; color:#245BFF; border-radius:25px; font-size:28px; font-weight:650;
}
QLabel#ProcessorStepTitle { color:#11234D; font-size:17px; font-weight:650; }
QLabel#ProcessorStepDetail { color:#647DAE; font-size:12px; }
QLabel#ProcessorDropTitle { color:#506A9F; font-size:17px; }
QLabel#ProcessorStepArrow { color:#C9D8FA; font-size:26px; }
QWidget#ProcessorStatRow { background:transparent; border:0; border-radius:0; }
QWidget#ProcessorStatusBar { background:#F3F7FF; border:0; border-radius:10px; }
QLabel#ProcessorBadge {
    color:#17336B; background:#F8FAFF; border:1px solid #E3EBFF; border-radius:13px;
    font-weight:550; padding:5px 10px;
}
QLabel#ProcessorStatValue { color:#102653; background:transparent; border:0; font-size:20px; font-weight:650; }
QLabel#ProcessorGpuState { color:#59709F; background:#EDF2FD; border-radius:9px; padding:2px 7px; font-size:12px; }
QLabel#ProcessorGpuState[available="true"] { color:#247044; background:#DCF5E5; }
QWidget#ProcessorDropZone {
    background:#F8FAFF; border:1px dashed #C9D9FF; border-radius:16px;
}
QWidget#ProcessorDropZone[dragging="true"] { background:#EDF3FF; border:2px dashed #245BFF; }
QWidget#ProcessorResultsActions { background:transparent; border-top:1px solid #ECF1FB; }

QPushButton {
    min-height:32px; padding:0 12px; border:1px solid #DDE6FA; border-radius:10px;
    background:#FFFFFF; color:#203964; font-size:14px; font-weight:550;
}
QPushButton:hover:enabled { background:#EEF4FF; border-color:#A9C0F7; color:#163D8A; }
QPushButton:pressed:enabled { background:#DFEAFF; border-color:#749CF1; }
QPushButton:disabled { background:#F1F5FC; border-color:#E8EEF9; color:#8597B9; }
QPushButton:focus, QPushButton[quiet="true"]:focus, QPushButton[primary="true"]:focus {
    border:2px solid #174BD5;
}
QPushButton[primary="true"], QDialogButtonBox QPushButton:default {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #2871FF,stop:1 #234AFF);
    border:1px solid #245BFF; color:#FFFFFF; font-weight:650;
}
QPushButton[primary="true"]:hover:enabled, QDialogButtonBox QPushButton:default:hover:enabled {
    background:#164FE8; border-color:#164FE8; color:#FFFFFF;
}
QPushButton[primary="true"]:pressed:enabled { background:#163FC0; color:#FFFFFF; }
QPushButton[primary="true"]:disabled, QDialogButtonBox QPushButton:default:disabled {
    background:#DCE7FD; border-color:#D6E1F8; color:#6984B7;
}
QPushButton[primary="true"]:focus, QDialogButtonBox QPushButton:default:focus { border:2px solid #103BB8; }
QPushButton#ProcessorStartAction { min-height:46px; font-size:17px; border-radius:16px; padding:0 24px; }
QPushButton#ProcessorFolderAction { min-height:44px; font-size:16px; border-radius:22px; padding:0 24px; }
QPushButton[quiet="true"] { background:transparent; border-color:transparent; color:#59709E; padding:0 8px; }
QPushButton[quiet="true"]:hover:enabled { background:#EDF3FF; border-color:#E0E9FC; color:#214B98; }
QPushButton[quiet="true"]:disabled { color:#93A2BF; background:transparent; border-color:transparent; }
QPushButton#ProcessorAdvancedToggle { background:transparent; border:0; color:#245BFF; text-align:left; padding:0; }
QPushButton#ProcessorAdvancedToggle:hover:enabled { color:#103BCB; }
QPushButton#ProcessorAdvancedToggle:focus { border:1px solid #245BFF; }
QPushButton#ProcessorNav, QPushButton#ProcessorNavActive {
    min-height:44px; text-align:left; padding:0 14px; border-radius:13px; font-size:15px;
}
QPushButton#ProcessorNav { background:transparent; border:1px solid transparent; color:#FFFFFF; }
QPushButton#ProcessorNav:hover { background:#3DFFFFFF; border-color:#55FFFFFF; }
QPushButton#ProcessorNavActive, QPushButton#ProcessorNav:checked {
    background:#FFFFFF; border:1px solid #F5F8FF; color:#245BFF; font-weight:650;
}
QPushButton#ProcessorNav:focus, QPushButton#ProcessorNavActive:focus { border:2px solid #FFFFFF; }
QPushButton#ProcessorCompactNav:checked { background:#E5EEFF; border-color:#B8CDFB; color:#174BD5; }
QPushButton#ProcessorCompactNav:focus { border:2px solid #174BD5; }

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    min-height:34px; background:#FDFEFF; border:1px solid #DFE7F9; border-radius:11px;
    color:#162951; selection-background-color:#245BFF; selection-color:#FFFFFF;
}
QComboBox { padding:0 12px; }
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover { border-color:#AAC1F6; }
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border:2px solid #5385F6; }
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background:#F0F4FC; border-color:#E7EDFA; color:#8999B8;
}
QSpinBox, QDoubleSpinBox { padding-left:10px; padding-right:22px; }
QSpinBox QLineEdit, QDoubleSpinBox QLineEdit, QComboBox QLineEdit {
    border:0; min-height:0; padding:0; background:transparent;
}
QComboBox QAbstractItemView {
    background:#FFFFFF; color:#17305F; border:1px solid #DCE6FA; border-radius:8px;
    selection-background-color:#E9F0FF; selection-color:#1B49A0;
}
QCheckBox { spacing:9px; min-height:24px; }
QCheckBox:focus { color:#174BD5; }

QTabWidget::pane { border:0; }
QTabBar::tab {
    padding:9px 12px; margin:0 4px 3px 0; border-bottom:2px solid transparent;
    background:transparent; color:#6076A1;
}
QTabBar::tab:hover { color:#245BFF; }
QTabBar::tab:selected { color:#1749BC; border-bottom:3px solid #245BFF; font-weight:650; }
QTableWidget {
    background:#FFFFFF; alternate-background-color:#F8FAFF; border:1px solid #E4EBF9; border-radius:12px;
    gridline-color:#EBF0FA; selection-background-color:#E8F0FF; selection-color:#173C8A;
}
QHeaderView { background:transparent; }
QHeaderView::section {
    padding:9px 8px; background:#F0F5FE; color:#46608C; border:0; font-size:12px; font-weight:600;
}
QTableWidget::item { padding:5px 6px; }
QAbstractItemView::item:hover:!selected { background:#F1F6FF; }
QLabel#ProcessorProgressTitle { color:#16345D; font-weight:550; }
QLabel#ProcessorProgressValue { color:#1749BC; font-weight:700; }
QProgressBar { min-height:14px; max-height:14px; background:#E4ECFD; border:0; border-radius:7px; }
QProgressBar::chunk {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #79A5FF,stop:1 #245BFF);
    border-radius:7px;
}
QProgressBar[textVisible="true"] {
    min-height:24px; max-height:24px; border-radius:12px; color:#14244E; text-align:center;
}
QProgressBar[textVisible="true"]::chunk { background:#A8C1FF; border-radius:12px; }
QScrollArea { border:0; background:transparent; }
QScrollBar:vertical { background:transparent; width:9px; margin:2px; }
QScrollBar:horizontal { background:transparent; height:9px; margin:2px; }
QScrollBar::handle { background:#CEDBF3; border-radius:4px; min-width:28px; min-height:28px; }
QScrollBar::handle:hover { background:#A1B8E7; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
QSlider::groove:horizontal { border:0; border-radius:3px; height:5px; background:#E1EAFE; }
QSlider::handle:horizontal { background:#245BFF; border:1px solid #245BFF; width:14px; margin:-5px 0; border-radius:7px; }
QSlider::handle:horizontal:focus { border:2px solid #133CB3; }
QToolTip { background:#FFFFFF; color:#17305F; border:1px solid #DCE6FA; border-radius:7px; padding:6px; }

QFileDialog QTreeView, QFileDialog QListView {
    background:#FFFFFF; alternate-background-color:#F7FAFF; border:1px solid #DFE8FA;
    border-radius:9px; selection-background-color:#E8F0FF; selection-color:#173C8A;
}
QFileDialog QToolButton { color:#4E689B; background:transparent; border:1px solid transparent; border-radius:6px; }
QFileDialog QToolButton:hover { background:#EDF3FF; border-color:#DDE7FB; }
QFileDialog QToolButton:focus { border-color:#5385F6; }
'''


def style_processor_titlebar(window):
    """Restyle the existing draggable caption without changing its controls."""
    bar = getattr(window, '_app_titlebar', None)
    if bar is None:
        return
    bar.setStyleSheet('''
        TitleBar {
            background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #F8FAFF,stop:1 #F1F6FF);
            border-bottom:1px solid #E4ECFA;
        }
    ''')
    bar.layout().setContentsMargins(16, 0, 8, 0)
    for label in bar.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
        if label.pixmap().isNull():
            label.setStyleSheet('font-size:15px; font-weight:700; color:#14244E; background:transparent;')
        else:
            artwork = edition_brand_pixmap('logo_p2.png', 28, 28)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setPixmap(artwork if not artwork.isNull()
                            else icon('eye', color='#245BFF', size=28).pixmap(28, 28))


class _ProcessorDialogTheme(QObject):
    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.Show and isinstance(widget, QDialog):
            ancestor = widget.parentWidget()
            while ancestor is not None:
                if ancestor is self.parent():
                    style_processor_titlebar(widget)
                    break
                ancestor = ancestor.parentWidget()
        return False


def install_processor_theme(window):
    """Apply the theme only to the processor and its descendants."""
    palette = window.palette()
    for role, color in (
        (QPalette.ColorRole.Window, '#F8FAFF'),
        (QPalette.ColorRole.Base, '#FFFFFF'),
        (QPalette.ColorRole.Highlight, '#245BFF'),
        (QPalette.ColorRole.HighlightedText, '#FFFFFF'),
        (QPalette.ColorRole.Text, '#14244E'),
        (QPalette.ColorRole.WindowText, '#14244E'),
    ):
        palette.setColor(role, QColor(color))
    window.setPalette(palette)
    window.setStyleSheet(PROCESSOR_STYLE)
    style_processor_titlebar(window)
    window._processor_dialog_theme = _ProcessorDialogTheme(window)
    QApplication.instance().installEventFilter(window._processor_dialog_theme)


def choose_source_directory(parent, initial):
    """Return an existing source directory selected in a themed Qt picker."""
    return _choose_source(parent, initial, archive=False)


def choose_source_zip(parent, initial):
    """Select one original ZIP without unpacking work on the UI thread."""
    return _choose_source(parent, initial, archive=True)


def _choose_source(parent, initial, *, archive):
    app = QApplication.instance()
    translator = QTranslator()
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    translated = translator.load('qtbase_zh_CN', translations) and app.installTranslator(translator)
    dialog = None
    try:
        dialog = QFileDialog(parent)
        options = QFileDialog.Option.DontUseNativeDialog
        if not archive:
            options |= QFileDialog.Option.ShowDirsOnly
        dialog.setOptions(options)
        dialog.setWindowTitle('导入原始数据 ZIP' if archive else '选择原始数据文件夹')
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile if archive else QFileDialog.FileMode.Directory)
        if archive:
            dialog.setNameFilter('ZIP 数据包 (*.zip *.ZIP)')
        dialog.setViewMode(QFileDialog.ViewMode.Detail)
        location = Path(initial).expanduser()
        dialog.setDirectory(str(location.parent if location.is_file() else location))
        for field, label in (
            (QFileDialog.DialogLabel.LookIn, '位置'),
            (QFileDialog.DialogLabel.FileName, 'ZIP 文件' if archive else '文件夹'),
            (QFileDialog.DialogLabel.FileType, '文件类型'),
            (QFileDialog.DialogLabel.Accept, '导入' if archive else '选择'),
            (QFileDialog.DialogLabel.Reject, '取消'),
        ):
            dialog.setLabelText(field, label)
        for view in dialog.findChildren(QTreeView):
            header = view.header()
            if header.count() == 4:
                header.setStretchLastSection(False)
                header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
                for column, width in ((1, 56), (2, 68), (3, 144)):
                    header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
                    header.resizeSection(column, width)
        install_chrome(dialog, resizable=True)
        style_processor_titlebar(dialog)
        dialog.resize(640, 440)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            folders = dialog.selectedFiles()
            if folders:
                return folders[0]
        return ''
    finally:
        if dialog is not None:
            dialog.deleteLater()
        if translated:
            app.removeTranslator(translator)
